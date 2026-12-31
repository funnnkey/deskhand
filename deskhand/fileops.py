"""File operations: list, search, summarise, deduplicate, organise, rename, move.

Everything here works on plain paths. The caller is responsible for guarding
those paths first (see safety.guard) and for confirming writes before they run.
The functions return plans, so --dry-run is just "build the plan, print it".
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl",
    ".log", ".py", ".js", ".ts", ".html", ".htm", ".xml", ".yaml", ".yml",
    ".ini", ".cfg", ".toml", ".srt",
}

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".svg"}


@dataclass
class Entry:
    path: Path
    size: int
    mtime: float
    is_dir: bool

    @property
    def name(self) -> str:
        return self.path.name

    def as_dict(self) -> Dict[str, object]:
        return {
            "path": str(self.path),
            "name": self.name,
            "size": self.size,
            "modified": datetime.fromtimestamp(self.mtime, timezone.utc).isoformat(timespec="seconds"),
            "is_dir": self.is_dir,
        }


def human_size(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return "%d B" % int(value)
            return "%.1f %s" % (value, unit)
        value /= 1024
    return "%.1f TB" % value


def _walk(root: Path, recursive: bool, include_hidden: bool) -> Iterable[Entry]:
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            if not include_hidden and child.name.startswith("."):
                continue
            try:
                is_dir = child.is_dir()
                if is_dir and child.is_symlink():
                    continue  # never follow a folder shortcut out of the tree
                stat = child.stat()
            except OSError:
                continue
            yield Entry(child, 0 if is_dir else stat.st_size, stat.st_mtime, is_dir)
            if recursive and is_dir:
                stack.append(child)


def list_dir(root: Path, recursive: bool = False, include_hidden: bool = False) -> List[Entry]:
    return list(_walk(root, recursive, include_hidden))


def read_text_file(path: Path, max_chars: int = 400_000) -> str:
    """Read a text file, or a PDF when pypdf is installed. Returns '' otherwise."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            import logging

            from pypdf import PdfReader  # optional dependency

            logging.getLogger("pypdf").setLevel(logging.ERROR)
        except ImportError:
            return ""
        try:
            reader = PdfReader(str(path))
            chunks = []
            for page in reader.pages[:50]:
                chunks.append(page.extract_text() or "")
            return ("\n".join(chunks))[:max_chars]
        except Exception:
            return ""
    if suffix not in TEXT_SUFFIXES:
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(max_chars)
    except OSError:
        return ""


def _parse_date(value: str) -> float:
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()


def search(
    root: Path,
    name: Optional[str] = None,
    text: Optional[str] = None,
    suffix: Optional[str] = None,
    min_size: Optional[int] = None,
    max_size: Optional[int] = None,
    newer_than: Optional[str] = None,
    older_than: Optional[str] = None,
    limit: int = 200,
    include_hidden: bool = False,
) -> List[Entry]:
    """Find files under root. Filters combine: every filter must match."""
    needle = text.lower() if text else None
    suffix = ("." + suffix.lstrip(".")).lower() if suffix else None
    after = _parse_date(newer_than) if newer_than else None
    before = _parse_date(older_than) if older_than else None

    hits: List[Entry] = []
    for entry in _walk(root, recursive=True, include_hidden=include_hidden):
        if entry.is_dir:
            continue
        if name and not fnmatch.fnmatch(entry.name.lower(), name.lower()):
            continue
        if suffix and entry.path.suffix.lower() != suffix:
            continue
        if min_size is not None and entry.size < min_size:
            continue
        if max_size is not None and entry.size > max_size:
            continue
        if after is not None and entry.mtime < after:
            continue
        if before is not None and entry.mtime > before:
            continue
        if needle:
            body = read_text_file(entry.path)
            if not body or needle not in body.lower():
                continue
        hits.append(entry)
        if len(hits) >= limit:
            break
    return hits


def sha256(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def find_duplicates(
    root: Path, min_size: int = 1, include_hidden: bool = False
) -> List[List[Path]]:
    """Groups of files with identical content, biggest waste first."""
    by_size: Dict[int, List[Path]] = {}
    for entry in _walk(root, recursive=True, include_hidden=include_hidden):
        if entry.is_dir or entry.size < min_size:
            continue
        by_size.setdefault(entry.size, []).append(entry.path)

    groups: List[List[Path]] = []
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        by_hash: Dict[str, List[Path]] = {}
        for path in paths:
            try:
                by_hash.setdefault(sha256(path), []).append(path)
            except OSError:
                continue
        for group in by_hash.values():
            if len(group) > 1:
                groups.append(sorted(group))

    groups.sort(key=lambda g: g[0].stat().st_size * (len(g) - 1), reverse=True)
    return groups


def summarize(root: Path, include_hidden: bool = False) -> Dict[str, object]:
    entries = _walk(root, recursive=True, include_hidden=include_hidden)
    files: List[Entry] = []
    dir_count = 0
    by_kind: Dict[str, int] = {}
    total = 0
    for entry in entries:
        if entry.is_dir:
            dir_count += 1
            continue
        files.append(entry)
        total += entry.size
        kind = entry.path.suffix.lower().lstrip(".") or "no extension"
        by_kind[kind] = by_kind.get(kind, 0) + 1

    files.sort(key=lambda e: e.size, reverse=True)
    return {
        "root": str(root),
        "file_count": len(files),
        "dir_count": dir_count,
        "total_bytes": total,
        "total_human": human_size(total),
        "by_kind": dict(sorted(by_kind.items(), key=lambda kv: kv[1], reverse=True)),
        "largest": [e.as_dict() for e in files[:10]],
        "newest": [e.as_dict() for e in sorted(files, key=lambda e: e.mtime, reverse=True)[:5]],
    }


def _bucket(entry: Entry, by: str) -> str:
    if by == "type":
        suffix = entry.path.suffix.lower().lstrip(".")
        return suffix or "no-extension"
    if by == "kind":
        suffix = entry.path.suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            return "images"
        if suffix in TEXT_SUFFIXES:
            return "text"
        if suffix in {".pdf"}:
            return "pdf"
        return suffix.lstrip(".") or "other"
    if by == "year":
        return datetime.fromtimestamp(entry.mtime).strftime("%Y")
    if by == "month":
        return datetime.fromtimestamp(entry.mtime).strftime("%Y-%m")
    raise ValueError("unknown grouping: %s (use type, kind, year or month)" % by)


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for n in range(2, 1000):
        candidate = path.with_name("%s (%d)%s" % (stem, n, suffix))
        if not candidate.exists():
            return candidate
    return path.with_name("%s (%d)%s" % (stem, os.getpid(), suffix))


def plan_organize(
    root: Path, by: str = "type", dest: Optional[Path] = None, include_hidden: bool = False
) -> List[Tuple[Path, Path]]:
    """Move the files sitting directly in root into subfolders named by bucket."""
    target_root = Path(dest) if dest else root
    plan: List[Tuple[Path, Path]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if entry.name.startswith(".") and not include_hidden:
            continue
        if not entry.is_file():
            continue
        bucket = _bucket(Entry(entry, 0, 0.0, False), by)
        destination = target_root / bucket / entry.name
        if destination.parent == entry.parent:
            continue  # already filed
        plan.append((entry, destination))
    return plan


def plan_rename(
    root: Path,
    pattern: str = "{stem}",
    prefix: Optional[str] = None,
    suffix: Optional[str] = None,
    start: int = 1,
    recursive: bool = False,
    include_hidden: bool = False,
) -> List[Tuple[Path, Path]]:
    """Rename files in order. {n} becomes a running number, {stem} the old name."""
    plan: List[Tuple[Path, Path]] = []
    entries = [
        e for e in _walk(root, recursive=recursive, include_hidden=include_hidden) if not e.is_dir
    ]
    entries.sort(key=lambda e: e.name.lower())
    for index, entry in enumerate(entries, start=start):
        stem = entry.path.stem
        if prefix:
            stem = "%s%s" % (prefix, stem)
        if suffix:
            stem = "%s%s" % (stem, suffix)
        new_stem = pattern.replace("{stem}", stem).replace("{n}", str(index))
        if not new_stem or new_stem == entry.path.stem:
            continue
        plan.append((entry.path, entry.path.with_name(new_stem + entry.path.suffix)))
    return plan


def apply_moves(
    plan: Sequence[Tuple[Path, Path]],
    journal=None,
    dry_run: bool = False,
    action: str = "move",
) -> List[Dict[str, object]]:
    """Carry out a plan of (source, destination) pairs."""
    results: List[Dict[str, object]] = []
    for source, destination in plan:
        record: Dict[str, object] = {"source": str(source), "destination": str(destination)}
        if dry_run:
            record["result"] = "planned"
            results.append(record)
            continue
        if not source.exists():
            record["result"] = "missing"
        elif destination.exists() and destination != source:
            record["result"] = "skipped, target exists"
        else:
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(destination))
                record["result"] = "done"
            except OSError as exc:
                record["result"] = "failed: %s" % exc
        if journal is not None:
            journal.record(action, **record)
        results.append(record)
    return results
