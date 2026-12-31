"""Path guards and confirmations.

Every path this tool reads or writes goes through `guard()`. A path is allowed
only when it sits inside one of the folders the user explicitly allowed. There
is no override flag: if a path is outside the allowlist the tool refuses and
tells you how to allow the folder, so a wrong argument can never quietly touch
the rest of the disk.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Iterable, List, Sequence


class NotAllowed(Exception):
    """A path is outside the allowed folders, or is a protected system path."""


class ConfirmationRequired(Exception):
    """A write was requested without a confirmation and without --yes."""


def _posix_system_dirs() -> List[Path]:
    return [Path(p) for p in (
        "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc",
        "/root", "/sbin", "/sys", "/usr", "/var/lib", "/var/run",
    )]


def _windows_system_dirs() -> List[Path]:
    out = []
    for env in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        raw = os.environ.get(env)
        if raw:
            out.append(Path(raw))
    return out


SYSTEM_DIRS = _posix_system_dirs() + _windows_system_dirs()


def resolve_target(path) -> Path:
    """Expand ~ and resolve symlinks without requiring the path to exist."""
    p = Path(os.path.expanduser(str(path)))
    try:
        return p.resolve()
    except OSError:
        return p.absolute()


def is_within(child: Path, root: Path) -> bool:
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


def is_system_path(path: Path) -> bool:
    if path.parent == path:  # filesystem root, or a drive root like C:\
        return True
    return any(is_within(path, d) for d in SYSTEM_DIRS if d.parent != d)


def guard(path, roots: Sequence[Path], must_exist: bool = False) -> Path:
    """Return the resolved path, or raise NotAllowed."""
    target = resolve_target(path)
    if is_system_path(target):
        raise NotAllowed("%s is a system location; deskhand does not touch it" % target)
    if not roots:
        raise NotAllowed(
            "no allowed folders are set yet. Allow one first:\n"
            '  deskhand config allow "C:\\Users\\You\\Documents"'
        )
    for root in roots:
        if target == root or is_within(target, root):
            break
    else:
        allowed = ", ".join(str(r) for r in roots)
        raise NotAllowed(
            "%s is outside the folders you allowed (%s).\n"
            "To allow it: deskhand config allow \"%s\"" % (target, allowed, target)
        )
    if must_exist and not target.exists():
        raise FileNotFoundError("no such file or folder: %s" % target)
    return target


def guard_all(paths: Iterable, roots: Sequence[Path]) -> List[Path]:
    return [guard(p, roots) for p in paths]


def confirm(question: str, assume_yes: bool = False) -> None:
    """Ask before writing. Without a terminal and without --yes, refuse."""
    if assume_yes:
        return
    if not sys.stdin.isatty():
        raise ConfirmationRequired(
            "this would change files, and there is no terminal to ask in.\n"
            "Re-run with --dry-run to see the plan, or add --yes to go ahead."
        )
    answer = input("%s [y/N] " % question).strip().lower()
    if answer not in ("y", "yes"):
        raise ConfirmationRequired("cancelled; nothing was changed")
