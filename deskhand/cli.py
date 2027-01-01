"""The command line: `deskhand <group> <command> [options]`.

Global flags come before the group, for example:
    deskhand --dry-run files organize "C:\\Users\\You\\Downloads"
"""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from pathlib import Path

from . import config as config_mod
from . import fileops, jobs, safety
from .journal import Journal
from .llm import LLM, LLMError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deskhand",
        description="A small local agent: tidies your files and prepares job applications.",
    )
    parser.add_argument("--config", help="path to config.json (default ~/.deskhand/config.json)")
    parser.add_argument("--dry-run", action="store_true", help="show the plan, change nothing")
    parser.add_argument("--yes", "-y", action="store_true", help="skip the confirmation prompt")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")

    groups = parser.add_subparsers(dest="group", required=True)

    groups.add_parser("doctor", help="check the setup and print what is configured")

    setup = groups.add_parser("setup", help="first run: create the config and allow one folder")
    setup.add_argument("folder", help="the folder deskhand may touch, for example ~/Documents")

    chat = groups.add_parser(
        "chat", help="talk to deskhand in plain words (local Ollama by default)"
    )
    chat.add_argument("--model", help="model name, for example llama3.1:8b")
    chat.add_argument("--base-url", help="OpenAI-compatible endpoint, for example http://localhost:11434/v1")

    config = groups.add_parser("config", help="set up and inspect the config file")
    config_sub = config.add_subparsers(dest="action", required=True)
    init = config_sub.add_parser("init", help="write a default config file")
    init.add_argument("--force", action="store_true", help="overwrite an existing config")
    config_sub.add_parser("show", help="print the config file")
    allow = config_sub.add_parser("allow", help="allow deskhand to touch a folder")
    allow.add_argument("folder", help="folder to allow, for example C:\\Users\\You\\Documents")

    files = groups.add_parser("files", help="list, search and tidy files")
    files_sub = files.add_subparsers(dest="action", required=True)

    list_cmd = files_sub.add_parser("list", help="list a folder")
    list_cmd.add_argument("path")
    list_cmd.add_argument("--recursive", "-r", action="store_true")
    list_cmd.add_argument("--hidden", action="store_true", help="include dotfiles")

    search = files_sub.add_parser("search", help="find files by name, text or date")
    search.add_argument("path")
    search.add_argument("--name", help="name pattern, for example *.pdf")
    search.add_argument("--text", help="only files whose text contains this")
    search.add_argument("--ext", help="file extension, for example pdf")
    search.add_argument("--min-size", type=int, help="minimum size in bytes")
    search.add_argument("--newer-than", help="YYYY-MM-DD")
    search.add_argument("--older-than", help="YYYY-MM-DD")
    search.add_argument("--limit", type=int, default=200)

    dups = files_sub.add_parser("dups", help="find duplicate files by content")
    dups.add_argument("path")
    dups.add_argument("--min-size", type=int, default=1)

    summary = files_sub.add_parser("summary", help="what is in this folder")
    summary.add_argument("path")

    organize = files_sub.add_parser("organize", help="move files into subfolders")
    organize.add_argument("path")
    organize.add_argument("--by", default="type", choices=["type", "kind", "year", "month"])
    organize.add_argument("--dest", help="put the subfolders here instead of inside path")

    rename = files_sub.add_parser("rename", help="rename files in a folder")
    rename.add_argument("path")
    rename.add_argument("--pattern", default="{stem}", help="use {stem} and {n}, for example '{n}-{stem}'")
    rename.add_argument("--prefix")
    rename.add_argument("--suffix")
    rename.add_argument("--start", type=int, default=1)
    rename.add_argument("--recursive", "-r", action="store_true")

    move = files_sub.add_parser("move", help="move one file or folder")
    move.add_argument("source")
    move.add_argument("destination")

    jobs_group = groups.add_parser("jobs", help="prepare job applications")
    jobs_sub = jobs_group.add_subparsers(dest="action", required=True)
    prepare = jobs_sub.add_parser("prepare", help="read a posting and draft the application")
    prepare.add_argument("url")
    prepare.add_argument("--posting-text", help="use a saved text file instead of fetching the URL")
    prepare.add_argument("--profile", help="path to your profile.json")
    prepare.add_argument("--open", action="store_true", help="open the posting in your browser")
    apply_cmd = jobs_sub.add_parser(
        "apply", help="open the posting in a browser, draft it, fill the form, stop before submit"
    )
    apply_cmd.add_argument("url")
    apply_cmd.add_argument("--cv", help="path to your CV file, uploaded if the form asks for one")
    apply_cmd.add_argument("--profile", help="path to your profile.json")
    apply_cmd.add_argument("--headless", action="store_true", help="run the browser without a window")
    apply_cmd.add_argument("--close", action="store_true", help="close the browser when the run ends")
    apply_cmd.add_argument("--timeout", type=float, default=45.0)

    profile = jobs_sub.add_parser("profile", help="show or create your profile file")
    profile.add_argument("--init", action="store_true", help="write an empty profile to fill in")

    log = groups.add_parser("log", help="read the file-operation log")
    log.add_argument("--count", type=int, default=20)

    return parser


def _cfg(args):
    if args.config:
        return config_mod.load(Path(args.config))
    return config_mod.load()


def _print(args, payload, lines=None):
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    for line in lines or []:
        print(line)


def cmd_chat(args) -> int:
    from . import chat as chat_mod

    cfg = _cfg(args)
    if not cfg.allowed_roots:
        print("no allowed folder yet, so deskhand could not read or change anything.")
        print("allow one first:  python3 -m deskhand config allow ~/Documents")
        return 2
    return chat_mod.run(
        cfg,
        model=args.model,
        base_url=args.base_url,
        assume_yes=args.yes,
        dry_run=args.dry_run,
    )


def cmd_doctor(args) -> int:
    from . import chat as chat_mod

    cfg = _cfg(args)
    roots = cfg.allowed_roots
    llm = LLM(cfg.api_key or "", cfg.base_url, cfg.model, cfg.timeout)
    chat_base, chat_model = chat_mod.resolve_endpoint(cfg)
    report = {
        "python": sys.version.split()[0],
        "config_path": str(cfg.path),
        "config_exists": cfg.path.exists(),
        "allowed_roots": [str(r) for r in roots],
        "log_path": str(cfg.log_path),
        "profile_path": str(cfg.profile_path),
        "applications_dir": str(cfg.applications_dir),
        "model_endpoint": cfg.base_url,
        "model": cfg.model,
        "api_key_set": llm.available,
        "chat_endpoint": chat_base,
        "chat_model": chat_model,
    }
    lines = [
        "python           %s" % report["python"],
        "config file      %s%s" % (report["config_path"], "" if report["config_exists"] else "  (not created yet)"),
        "allowed folders  %s" % (", ".join(report["allowed_roots"]) or "none yet - run: deskhand config allow <folder>"),
        "operation log    %s" % report["log_path"],
        "profile          %s" % report["profile_path"],
        "applications     %s" % report["applications_dir"],
        "model            %s at %s" % (cfg.model, cfg.base_url),
        "API key          %s" % ("set" if llm.available else "not set - file commands work without it"),
        "chat             %s at %s" % (chat_model, chat_base),
    ]
    _print(args, report, lines)
    return 0


def cmd_setup(args) -> int:
    cfg = config_mod.load()
    if not cfg.path.exists():
        cfg = config_mod.init()
    cfg = config_mod.allow_root(cfg, args.folder)
    print("config written to %s" % cfg.path)
    print("allowed folder  %s" % ", ".join(str(r) for r in cfg.allowed_roots))
    print("")
    return cmd_doctor(args)


def cmd_config(args) -> int:
    if args.action == "init":
        cfg = config_mod.init(force=args.force)
        _print(args, {"config": str(cfg.path)}, ["wrote %s" % cfg.path])
        return 0
    if args.action == "show":
        cfg = _cfg(args)
        _print(args, cfg.to_json(), [json.dumps(cfg.to_json(), indent=2)])
        return 0
    if args.action == "allow":
        cfg = _cfg(args)
        cfg = config_mod.allow_root(cfg, args.folder)
        roots = [str(r) for r in cfg.allowed_roots]
        _print(args, {"allowed_roots": roots}, ["allowed: %s" % "\n         ".join(roots)])
        return 0
    return 2


def _entries_payload(entries):
    return [e.as_dict() for e in entries]


def cmd_files(args) -> int:
    cfg = _cfg(args)
    roots = cfg.allowed_roots
    journal = Journal(cfg.log_path)

    if args.action == "list":
        root = safety.guard(args.path, roots, must_exist=True)
        entries = fileops.list_dir(root, recursive=args.recursive, include_hidden=args.hidden)
        lines = ["%10s  %s" % ("", root)]
        for entry in entries:
            marker = "dir " if entry.is_dir else fileops.human_size(entry.size)
            lines.append("%10s  %s" % (marker, entry.path.relative_to(root)))
        lines.append("%d entries" % len(entries))
        _print(args, {"root": str(root), "entries": _entries_payload(entries)}, lines)
        return 0

    if args.action == "search":
        root = safety.guard(args.path, roots, must_exist=True)
        entries = fileops.search(
            root,
            name=args.name,
            text=args.text,
            suffix=args.ext,
            min_size=args.min_size,
            newer_than=args.newer_than,
            older_than=args.older_than,
            limit=args.limit,
        )
        lines = ["%10s  %s" % (fileops.human_size(e.size), e.path) for e in entries]
        lines.append("%d matches" % len(entries))
        _print(args, {"root": str(root), "count": len(entries), "matches": _entries_payload(entries)}, lines)
        return 0

    if args.action == "dups":
        root = safety.guard(args.path, roots, must_exist=True)
        groups = fileops.find_duplicates(root, min_size=args.min_size)
        wasted = sum(g[0].stat().st_size * (len(g) - 1) for g in groups)
        lines = []
        for group in groups:
            lines.append("%s each:" % fileops.human_size(group[0].stat().st_size))
            lines.extend("   %s" % p for p in group)
        lines.append("%d groups, %s recoverable" % (len(groups), fileops.human_size(wasted)))
        _print(
            args,
            {
                "root": str(root),
                "groups": [[str(p) for p in g] for g in groups],
                "recoverable_bytes": wasted,
            },
            lines,
        )
        return 0

    if args.action == "summary":
        root = safety.guard(args.path, roots, must_exist=True)
        data = fileops.summarize(root)
        lines = [
            "%s" % data["root"],
            "%d files in %d folders, %s total" % (data["file_count"], data["dir_count"], data["total_human"]),
            "by type: " + ", ".join("%s %d" % (k, v) for k, v in list(data["by_kind"].items())[:10]),
            "largest:",
        ]
        lines.extend("   %10s  %s" % (fileops.human_size(e["size"]), e["path"]) for e in data["largest"][:5])
        _print(args, data, lines)
        return 0

    if args.action in ("organize", "rename"):
        root = safety.guard(args.path, roots, must_exist=True)
        if args.action == "organize":
            dest = safety.guard(args.dest, roots) if args.dest else None
            plan = fileops.plan_organize(root, by=args.by, dest=dest)
            action = "organize"
        else:
            plan = fileops.plan_rename(
                root,
                pattern=args.pattern,
                prefix=args.prefix,
                suffix=args.suffix,
                start=args.start,
                recursive=args.recursive,
            )
            action = "rename"
        if not plan:
            _print(args, {"root": str(root), "plan": []}, ["nothing to do in %s" % root])
            return 0
        lines = ["%s -> %s" % (src, dst) for src, dst in plan]
        if args.dry_run:
            lines.append("dry run: %d changes planned, nothing written" % len(plan))
            _print(args, {"root": str(root), "dry_run": True, "plan": [list(map(str, p)) for p in plan]}, lines)
            return 0
        _print(args, {"root": str(root), "plan": [list(map(str, p)) for p in plan]}, lines)
        safety.confirm("Apply these %d changes in %s?" % (len(plan), root), assume_yes=args.yes)
        results = fileops.apply_moves(plan, journal=journal, dry_run=False, action=action)
        done = sum(1 for r in results if r["result"] == "done")
        print("%d done, %d skipped, logged to %s" % (
            done, len(results) - done, cfg.log_path))
        return 0

    if args.action == "move":
        source = safety.guard(args.source, roots, must_exist=True)
        destination = safety.guard(args.destination, roots)
        plan = [(source, destination / source.name if destination.is_dir() else destination)]
        _print(args, {"plan": [list(map(str, p)) for p in plan]},
               ["%s -> %s" % (source, plan[0][1])])
        if args.dry_run:
            print("dry run: nothing moved")
            return 0
        safety.confirm("Move this?", assume_yes=args.yes)
        results = fileops.apply_moves(plan, journal=journal, dry_run=False, action="move")
        print(results[0]["result"])
        return 0

    return 2


def cmd_jobs(args) -> int:
    cfg = _cfg(args)
    journal = Journal(cfg.log_path)
    profile_path = Path(args.profile) if getattr(args, "profile", None) else cfg.profile_path

    if args.action == "profile":
        if args.init:
            path = jobs.save_profile(profile_path, jobs.profile_template())
            _print(args, {"profile": str(path)}, ["wrote an empty profile to %s" % path,
                                                  "fill in the fields, keep it out of git"])
            return 0
        profile = jobs.load_profile(profile_path)
        _print(args, profile, [json.dumps(profile, indent=2)])
        return 0

    if args.action == "apply":
        from . import browser as browser_mod

        llm = LLM(cfg.api_key or "", cfg.base_url, cfg.model, cfg.timeout)
        profile = jobs.load_profile(profile_path)
        cv_path = None
        if args.cv:
            cv_path = str(safety.guard(args.cv, cfg.allowed_roots, must_exist=True))
        report = browser_mod.run(
            args.url,
            cfg,
            llm,
            profile,
            cv_path=cv_path,
            dry_run=args.dry_run,
            headless=args.headless,
            keep_open=not args.close,
            timeout=args.timeout,
        )
        journal.record(
            "job_apply",
            url=args.url,
            filled=[f.get("field") for f in report.get("filled", [])],
            submitted=False,
        )
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 0
        bundle = report.get("bundle") or {}
        extracted = (bundle or {}).get("extracted") or {}
        print("role          %s" % (extracted.get("role") or "not stated"))
        print("apply via     %s" % (extracted.get("how_to_apply") or "see the posting"))
        print("")
        for item in report.get("filled", []):
            print("filled   %-14s %s" % (item["field"], str(item["value"])[:70]))
        for item in report.get("left_blank", []):
            print("skipped  %-14s %s" % (item["field"], item["reason"]))
        for shot in report.get("screenshots", []):
            print("shot     %s" % shot)
        if report.get("submit_buttons_not_clicked"):
            print("")
            print("Left for you: %s" % ", ".join(report["submit_buttons_not_clicked"]))
        print("")
        print("Nothing was submitted. The last click is yours.")
        return 0

    if args.action == "prepare":
        llm = LLM(cfg.api_key or "", cfg.base_url, cfg.model, cfg.timeout)
        profile = jobs.load_profile(profile_path)
        if args.posting_text:
            text_path = Path(args.posting_text)
            if not text_path.exists():
                raise FileNotFoundError("no such file: %s" % text_path)
            result = jobs.prepare_text(
                text_path.read_text(encoding="utf-8", errors="replace"),
                args.url,
                cfg,
                llm,
                profile=profile,
                dry_run=args.dry_run,
            )
        else:
            result = jobs.prepare(args.url, cfg, llm, profile=profile, dry_run=args.dry_run)

        if not args.json:
            extracted = result["extracted"]
            print("role          %s" % (extracted.get("role") or "not stated"))
            print("organisation  %s" % (extracted.get("organisation") or "not stated"))
            print("location      %s" % (extracted.get("location") or "not stated"))
            print("apply via     %s" % (extracted.get("how_to_apply") or "see the posting"))
            if extracted.get("emails"):
                print("emails        %s" % ", ".join(extracted["emails"]))
            if extracted.get("deadline"):
                print("deadline      %s" % extracted["deadline"])
            print("drafted with  %s" % ("your model" if result["used_model"] else "the offline template"))
            print()
            print(result["cover_note"])
            print()
            if result.get("written"):
                print("written to %s" % result["folder"])
            else:
                print("dry run: nothing written")
            print("nothing was submitted. Send it yourself when you are happy with it.")
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        journal.record("job_prepare", url=args.url, folder=result.get("folder"), submitted=False)
        if args.open:
            webbrowser.open(args.url)
        return 0

    return 2


def cmd_log(args) -> int:
    cfg = _cfg(args)
    entries = Journal(cfg.log_path).tail(count=args.count)
    if args.json:
        print(json.dumps(entries, indent=2, ensure_ascii=False))
    else:
        for entry in entries:
            print(json.dumps(entry, ensure_ascii=False))
        if not entries:
            print("no operations logged yet (%s)" % cfg.log_path)
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.group == "doctor":
            return cmd_doctor(args)
        if args.group == "setup":
            return cmd_setup(args)
        if args.group == "chat":
            return cmd_chat(args)
        if args.group == "config":
            return cmd_config(args)
        if args.group == "files":
            return cmd_files(args)
        if args.group == "jobs":
            return cmd_jobs(args)
        if args.group == "log":
            return cmd_log(args)
        parser.error("unknown command")
    except (safety.NotAllowed, safety.ConfirmationRequired) as exc:
        print("stopped: %s" % exc, file=sys.stderr)
        return 2
    except (FileNotFoundError, NotADirectoryError) as exc:
        print("stopped: %s" % exc, file=sys.stderr)
        return 2
    except (LLMError, RuntimeError) as exc:
        print("stopped: %s" % exc, file=sys.stderr)
        return 2
    return 0
