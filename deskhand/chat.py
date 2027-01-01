"""Chat mode: say what you want in plain words, deskhand does it.

This is a conversation on top of the operations that already exist. The model
chooses among them as tools and nothing else is exposed:

    files summary, search, dups, organize, rename, move, jobs prepare

Three rules hold in here, exactly as they do on the command line:

* every path goes through `safety.guard`, so the allowlist still applies and a
  path outside it is refused rather than asked about;
* reading is free, and anything that changes files prints its plan and waits
  for a plain yes in the same conversation;
* it never submits an application and it never asks for or stores a password.
  There is no tool for either, so the model cannot do it even if asked.

The default endpoint is a local Ollama server, so nothing leaves the machine.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import fileops, jobs, safety
from .journal import Journal
from .llm import LLM, LLMError, is_local_url

OLLAMA_BASE_URL = "http://localhost:11434/v1"
OLLAMA_MODEL = "qwen3:4b"
OPENAI_BASE_URL = "https://api.openai.com/v1"
OPENAI_MODEL = "gpt-4o-mini"

MAX_TOOL_ROUNDS = 8          # model calls in a row before we stop a runaway turn
HISTORY_LIMIT = 30           # messages kept, so follow-ups still make sense
PLAN_LINES_SHOWN = 40        # a long plan is summarised, not dumped
QUIT_WORDS = ("/quit", "/exit", "/bye")


class ToolArgumentError(ValueError):
    """The model called a tool without the arguments it needs."""


@dataclass
class ToolCall:
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    id: str = "call-1"
    source: str = "tool_calls"   # "tool_calls", or "content" for a JSON reply
    error: Optional[str] = None  # set when the call cannot be run as sent


@dataclass
class ToolResult:
    text: str                      # what the model is told happened
    ok: bool = True
    display: List[str] = field(default_factory=list)  # what the person sees
    changed: bool = False


# ---------------------------------------------------------------------------
# endpoint and model
# ---------------------------------------------------------------------------

def resolve_endpoint(cfg, model: Optional[str] = None, base_url: Optional[str] = None) -> Tuple[str, str]:
    """Pick the endpoint and model for chat.

    With no key and no base URL anywhere, this is Ollama on this machine.
    """
    base = base_url or os.environ.get("DESKHAND_BASE_URL") or cfg.explicit_base_url
    name = model or os.environ.get("DESKHAND_MODEL") or cfg.explicit_model
    if not base:
        base = OPENAI_BASE_URL if cfg.api_key else OLLAMA_BASE_URL
    if not name:
        name = OLLAMA_MODEL if is_local_url(base) else OPENAI_MODEL
    return base, name


def connection_help(base_url: str, model: str, reason: str) -> List[str]:
    lines = ["can't reach a model at %s" % base_url, "  (%s)" % reason]
    if is_local_url(base_url):
        lines += [
            "",
            "Ollama is not running. Start it in another terminal:",
            "    ollama serve",
            "",
            "then pull a model, once:",
            "    ollama pull %s" % model,
        ]
    else:
        lines += ["", "check DESKHAND_BASE_URL, and that this machine is online."]
    return lines


def model_help(exc: LLMError, base_url: str, model: str) -> str:
    if exc.status == 404 and is_local_url(base_url):
        return "the model %s is not pulled yet. Run: ollama pull %s" % (model, model)
    return str(exc)


# ---------------------------------------------------------------------------
# tool-call parsing
# ---------------------------------------------------------------------------

def parse_tool_calls(message: Dict[str, Any]) -> List[ToolCall]:
    """Read the tool calls out of one assistant message.

    Understands the OpenAI shape (`tool_calls`, arguments as a JSON string or as
    an object) and, for small local models that cannot do that, a single JSON
    object in `content` naming a tool and its arguments.
    """
    calls: List[ToolCall] = []
    raw_calls = message.get("tool_calls") or []
    if isinstance(raw_calls, list):
        for index, item in enumerate(raw_calls):
            if not isinstance(item, dict):
                continue
            function = item.get("function") or {}
            name = function.get("name") or item.get("name") or ""
            call = ToolCall(
                name=str(name).strip(),
                id=str(item.get("id") or "call-%d" % (index + 1)),
            )
            call.arguments, call.error = _read_arguments(function.get("arguments"))
            if not call.name:
                call.error = "the model asked for a tool but did not say which one"
            calls.append(call)
    if calls:
        return calls
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        fallback = _call_from_text(content)
        if fallback is not None:
            return [fallback]
    return []


def _read_arguments(raw: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}, None
    if isinstance(raw, dict):
        return raw, None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            return {}, "the arguments were not valid JSON (%s)" % exc
        if isinstance(parsed, dict):
            return parsed, None
        return {}, "the arguments were not a JSON object"
    return {}, "the arguments were not something deskhand can read"


def _call_from_text(content: str) -> Optional[ToolCall]:
    """A JSON tool call written in the reply instead of in tool_calls."""
    text = content.strip()
    if text.startswith("```"):
        lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
        text = "\n".join(lines).strip()
    if not text.startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    name = parsed.get("name") or parsed.get("tool") or parsed.get("function")
    if isinstance(name, dict):
        name = name.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    raw_args = parsed.get("arguments", parsed.get("parameters", parsed.get("args", {})))
    arguments, error = _read_arguments(raw_args)
    return ToolCall(
        name=name.strip(),
        arguments=arguments,
        id="call-text-1",
        source="content",
        error=error,
    )


# ---------------------------------------------------------------------------
# the tools: the existing capabilities, and nothing new
# ---------------------------------------------------------------------------

def tool_schemas() -> List[Dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "files_summary",
                "description": (
                    "Summarise a folder: how many files and subfolders, the total size, "
                    "the file types and the biggest files. Read-only, changes nothing."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "the folder, for example ~/Documents"}
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "files_search",
                "description": (
                    "Find files under a folder by name pattern, by text inside the file, "
                    "by extension or by date. Read-only, changes nothing."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "the folder to search in"},
                        "name": {"type": "string", "description": "name pattern such as *.pdf"},
                        "text": {"type": "string", "description": "only files whose text contains this"},
                        "ext": {"type": "string", "description": "file extension, for example pdf"},
                        "newer_than": {"type": "string", "description": "date, YYYY-MM-DD"},
                        "older_than": {"type": "string", "description": "date, YYYY-MM-DD"},
                        "limit": {"type": "integer", "description": "most results to return, default 50"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "files_dups",
                "description": (
                    "Find files with identical content under a folder and say how much space "
                    "the copies take. Read-only, deletes nothing."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "the folder to look in"},
                        "min_size": {"type": "integer", "description": "ignore files smaller than this, in bytes"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "files_organize",
                "description": (
                    "Move the files sitting in a folder into subfolders grouped by type, kind, "
                    "year or month. The person sees the plan and must say yes before anything moves."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "the folder to tidy"},
                        "by": {
                            "type": "string",
                            "enum": ["type", "kind", "year", "month"],
                            "description": "how to group the files, default type",
                        },
                        "dest": {"type": "string", "description": "put the subfolders here instead"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "files_rename",
                "description": (
                    "Rename the files in a folder in order. {stem} is the old name and {n} a "
                    "running number. The person sees the plan and must say yes first."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "the folder whose files get renamed"},
                        "pattern": {"type": "string", "description": "for example '{n}-{stem}'"},
                        "prefix": {"type": "string"},
                        "suffix": {"type": "string"},
                        "start": {"type": "integer", "description": "first number, default 1"},
                        "recursive": {"type": "boolean", "description": "include subfolders"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "files_move",
                "description": (
                    "Move one file or folder to a new place. The person sees the plan and must "
                    "say yes first."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "source": {"type": "string", "description": "the file or folder to move"},
                        "destination": {"type": "string", "description": "a folder to move it into, or the new path"},
                    },
                    "required": ["source", "destination"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "jobs_prepare",
                "description": (
                    "Read a job posting and draft a cover note and the answers for its form into "
                    "deskhand's own applications folder. It never submits anything. Ask first: "
                    "this reads the link and writes files."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "the posting link"},
                        "posting_text": {
                            "type": "string",
                            "description": "a saved text file to use instead of fetching the link",
                        },
                    },
                    "required": ["url"],
                },
            },
        },
    ]


def tool_names() -> List[str]:
    return [schema["function"]["name"] for schema in tool_schemas()]


# --- helpers ---------------------------------------------------------------

def _text(args: Dict[str, Any], key: str, required: bool = True) -> str:
    value = args.get(key)
    if value is None:
        if required:
            raise ToolArgumentError("the %s argument is missing" % key)
        return ""
    value = str(value).strip()
    if required and not value:
        raise ToolArgumentError("the %s argument is empty" % key)
    return value


def _int(args: Dict[str, Any], key: str, default: Optional[int] = None) -> Optional[int]:
    value = args.get(key)
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ToolArgumentError("%s should be a whole number" % key)


def _bool(args: Dict[str, Any], key: str) -> bool:
    value = args.get(key)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y")


def _short(value: Any, limit: int = 60) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _plural(count: int, word: str) -> str:
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def _entry_line(entry) -> str:
    return "%s  (%s)" % (entry.path, fileops.human_size(entry.size))


# --- read tools ------------------------------------------------------------

def tool_files_summary(args: Dict[str, Any], session) -> ToolResult:
    root = safety.guard(_text(args, "path"), session.roots, must_exist=True)
    data = fileops.summarize(root)
    kinds = ", ".join("%s %d" % (k, v) for k, v in list(data["by_kind"].items())[:8]) or "none"
    biggest = ", ".join(
        "%s (%s)" % (Path(e["path"]).name, fileops.human_size(e["size"])) for e in data["largest"][:3]
    )
    text = "%s holds %s in %s, %s in total. Types: %s. Biggest: %s." % (
        data["root"],
        _plural(data["file_count"], "file"),
        _plural(data["dir_count"], "folder"),
        data["total_human"],
        kinds,
        biggest or "none",
    )
    display = [
        "%s: %s in %s, %s" % (
            data["root"],
            _plural(data["file_count"], "file"),
            _plural(data["dir_count"], "folder"),
            data["total_human"],
        ),
        "types: %s" % kinds,
    ]
    return ToolResult(text=text, display=display)


def tool_files_search(args: Dict[str, Any], session) -> ToolResult:
    root = safety.guard(_text(args, "path"), session.roots, must_exist=True)
    limit = _int(args, "limit", 50) or 50
    limit = max(1, min(limit, 200))
    entries = fileops.search(
        root,
        name=_text(args, "name", required=False) or None,
        text=_text(args, "text", required=False) or None,
        suffix=_text(args, "ext", required=False) or None,
        newer_than=_text(args, "newer_than", required=False) or None,
        older_than=_text(args, "older_than", required=False) or None,
        limit=limit,
    )
    if not entries:
        return ToolResult(text="no files matched in %s" % root, display=["no matches in %s" % root])
    listed = "; ".join(_entry_line(e) for e in entries[:40])
    text = "%d matches in %s: %s" % (len(entries), root, listed)
    display = ["%d matches in %s" % (len(entries), root)]
    display.extend("  %s" % _entry_line(e) for e in entries[:10])
    if len(entries) > 10:
        display.append("  ... and %d more" % (len(entries) - 10))
    return ToolResult(text=text, display=display)


def tool_files_dups(args: Dict[str, Any], session) -> ToolResult:
    root = safety.guard(_text(args, "path"), session.roots, must_exist=True)
    min_size = _int(args, "min_size", 1) or 1
    groups = fileops.find_duplicates(root, min_size=min_size)
    if not groups:
        return ToolResult(text="no duplicate files in %s" % root, display=["no duplicates in %s" % root])
    wasted = sum(g[0].stat().st_size * (len(g) - 1) for g in groups)
    parts = []
    display = []
    for group in groups[:20]:
        size = fileops.human_size(group[0].stat().st_size)
        parts.append("%s each: %s" % (size, ", ".join(str(p) for p in group)))
        display.append("%s each:" % size)
        display.extend("  %s" % p for p in group)
    text = "%d groups of identical files in %s, %s recoverable. %s" % (
        len(groups),
        root,
        fileops.human_size(wasted),
        " | ".join(parts),
    )
    display.append("%d groups, %s recoverable" % (len(groups), fileops.human_size(wasted)))
    return ToolResult(text=text, display=display)


# --- write tools -----------------------------------------------------------

def tool_files_organize(args: Dict[str, Any], session) -> ToolResult:
    root = safety.guard(_text(args, "path"), session.roots, must_exist=True)
    by = _text(args, "by", required=False) or "type"
    if by not in ("type", "kind", "year", "month"):
        raise ToolArgumentError("by must be one of type, kind, year, month")
    dest = None
    if _text(args, "dest", required=False):
        dest = safety.guard(_text(args, "dest"), session.roots)
    plan = fileops.plan_organize(root, by=by, dest=dest)
    question = "Move %d files in %s into subfolders by %s?" % (len(plan), root, by)
    return session.apply_plan(plan, "organize", question)


def tool_files_rename(args: Dict[str, Any], session) -> ToolResult:
    root = safety.guard(_text(args, "path"), session.roots, must_exist=True)
    pattern = _text(args, "pattern", required=False) or "{stem}"
    plan = fileops.plan_rename(
        root,
        pattern=pattern,
        prefix=_text(args, "prefix", required=False) or None,
        suffix=_text(args, "suffix", required=False) or None,
        start=_int(args, "start", 1) or 1,
        recursive=_bool(args, "recursive"),
    )
    question = "Rename %d files in %s?" % (len(plan), root)
    return session.apply_plan(plan, "rename", question)


def tool_files_move(args: Dict[str, Any], session) -> ToolResult:
    source = safety.guard(_text(args, "source"), session.roots, must_exist=True)
    destination = safety.guard(_text(args, "destination"), session.roots)
    target = destination / source.name if destination.is_dir() else destination
    plan = [(source, target)]
    question = "Move %s to %s?" % (source, target)
    return session.apply_plan(plan, "move", question)


def tool_jobs_prepare(args: Dict[str, Any], session) -> ToolResult:
    url = _text(args, "url", required=False)
    posting_text_path = _text(args, "posting_text", required=False)
    if not url and not posting_text_path:
        raise ToolArgumentError("give a url, or a posting_text file")
    text = ""
    if posting_text_path:
        source = safety.guard(posting_text_path, session.roots, must_exist=True)
        text = source.read_text(encoding="utf-8", errors="replace")
        url = url or "saved text: %s" % source
    session.say("  plan: read %s and write a folder under %s" % (url, session.cfg.applications_dir))
    if session.dry_run:
        session.say("  dry run: nothing written")
        return ToolResult(
            text="dry run: the posting was not written. Nothing was submitted.",
        )
    if not session.ask_yes("Prepare an application for this posting? Nothing gets sent."):
        session.say("  cancelled; nothing was written")
        return ToolResult(
            text="the user did not say yes, so nothing was written. Do not try again unless they ask.",
            ok=False,
        )
    profile = jobs.load_profile(session.cfg.profile_path)
    if posting_text_path:
        result = jobs.prepare_text(text, url, session.cfg, session.llm, profile=profile)
    else:
        result = jobs.prepare(url, session.cfg, session.llm, profile=profile)
    extracted = result.get("extracted") or {}
    session.journal.record("job_prepare", url=url, folder=result.get("folder"), submitted=False)
    display = [
        "role: %s" % (extracted.get("role") or "not stated"),
        "organisation: %s" % (extracted.get("organisation") or "not stated"),
        "",
        result["cover_note"],
        "",
        "written to %s" % result.get("folder"),
        "nothing was submitted. Sending it is yours.",
    ]
    return ToolResult(
        text="prepared an application folder at %s for %s. The cover note is shown to the user. "
        "Nothing was submitted; deskhand has no way to submit." % (
            result.get("folder"),
            extracted.get("role") or "the role",
        ),
        display=display,
        changed=True,
    )


TOOLS: Dict[str, Callable[[Dict[str, Any], Any], ToolResult]] = {
    "files_summary": tool_files_summary,
    "files_search": tool_files_search,
    "files_dups": tool_files_dups,
    "files_organize": tool_files_organize,
    "files_rename": tool_files_rename,
    "files_move": tool_files_move,
    "jobs_prepare": tool_jobs_prepare,
}


# ---------------------------------------------------------------------------
# the system prompt
# ---------------------------------------------------------------------------

def system_prompt(cfg) -> str:
    roots = [str(r) for r in cfg.allowed_roots] or ["none yet - the user must allow a folder first"]
    return "\n".join(
        [
            "You are deskhand, a small agent running on the user's own computer.",
            "You tidy their files and you prepare job applications. You are talking to them in a terminal.",
            "",
            "The folders you may touch: %s" % ", ".join(roots),
            "",
            "Rules, which you never break:",
            "- Every path you pass to a tool is checked against those folders. A path outside them is",
            "  refused, and you tell the user plainly instead of trying another path.",
            "- Reading is free. Anything that changes files shows the user a plan and asks for a yes,",
            "  so say in one line what you are about to do, then call the tool.",
            "- You never submit a job application and you never ask for or store a password. You have",
            "  no tool for either. If the user asks, say that this is done by hand, on purpose.",
            "- If a tool returns an error or a refusal, tell the user what happened in plain words.",
            "  Do not retry the same call with the same arguments.",
            "- If the user has not said which folder they mean and it is not obvious, ask which folder",
            "  before calling a tool.",
            "",
            "Keep replies short: one or two sentences, plain words, no tables, no markdown headings.",
            "Report what actually happened, with the numbers the tool gave you.",
        ]
    )


# ---------------------------------------------------------------------------
# the session
# ---------------------------------------------------------------------------

class Session:
    """One conversation: history, tools, confirmations, and the log."""

    def __init__(
        self,
        cfg,
        llm: LLM,
        input_fn: Callable[[str], str] = input,
        output_fn: Callable[[str], None] = print,
        assume_yes: bool = False,
        dry_run: bool = False,
        journal: Optional[Journal] = None,
    ):
        self.cfg = cfg
        self.llm = llm
        self.input_fn = input_fn
        self.output_fn = output_fn
        self.assume_yes = assume_yes
        self.dry_run = dry_run
        self.journal = journal if journal is not None else Journal(cfg.log_path)
        self.schemas = tool_schemas()
        self.messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt(cfg)}]
        self.asked = 0  # confirmations shown, useful in tests and in the transcript

    # --- display -----------------------------------------------------
    @property
    def roots(self):
        return self.cfg.allowed_roots

    def say(self, line: str = "") -> None:
        self.output_fn(line)

    def say_lines(self, lines) -> None:
        for line in lines:
            self.output_fn(line)

    # --- confirmation ------------------------------------------------
    def ask_yes(self, question: str) -> bool:
        """The one place a change is approved. Anything but yes means no."""
        self.asked += 1
        if self.assume_yes:
            self.say("%s [y/N]" % question)
            self.say("yes (--yes)")
            return True
        self.say("%s [y/N]" % question)
        try:
            answer = self.input_fn("> ")
        except EOFError:
            self.say("")
            return False
        return str(answer).strip().lower() in ("y", "yes")

    # --- plans -------------------------------------------------------
    def apply_plan(self, plan, action: str, question: str) -> ToolResult:
        if not plan:
            self.say("  nothing to do")
            return ToolResult(text="there is nothing to do: no files would change.", display=["nothing to do"])
        lines = ["  %s -> %s" % (src, dst) for src, dst in plan]
        self.say_lines(lines[:PLAN_LINES_SHOWN])
        if len(lines) > PLAN_LINES_SHOWN:
            self.say("  ... and %d more" % (len(lines) - PLAN_LINES_SHOWN))
        if self.dry_run:
            self.say("  dry run: %d changes planned, nothing written" % len(plan))
            return ToolResult(
                text="dry run: %d changes were planned and nothing was written." % len(plan),
            )
        if not self.ask_yes(question):
            self.say("  cancelled; nothing was changed")
            return ToolResult(
                text="the user did not say yes, so nothing was changed. Do not try again unless they ask.",
                ok=False,
            )
        results = fileops.apply_moves(plan, journal=self.journal, dry_run=False, action=action)
        done = sum(1 for r in results if r["result"] == "done")
        summary = "%d done, %d skipped or failed" % (done, len(results) - done)
        self.say("  " + summary + " (logged to %s)" % self.cfg.log_path)
        return ToolResult(
            text="%s. %d of %d changes applied and logged to %s." % (
                summary,
                done,
                len(results),
                self.cfg.log_path,
            ),
            changed=done > 0,
        )

    # --- one tool call -----------------------------------------------
    def run_call(self, call: ToolCall) -> ToolResult:
        self.say("  [%s] %s" % (call.name, _short(json.dumps(call.arguments, ensure_ascii=False), 120)))
        if call.error:
            result = ToolResult(
                text="that call could not be run: %s. Say so to the user." % call.error,
                ok=False,
            )
        elif call.name not in TOOLS:
            result = ToolResult(
                text="there is no tool called %s. The tools are: %s." % (
                    call.name or "(none)",
                    ", ".join(tool_names()),
                ),
                ok=False,
            )
        else:
            try:
                result = TOOLS[call.name](call.arguments, self)
            except safety.NotAllowed as exc:
                # Refused, not asked about: the allowlist is not a negotiation.
                self.say("  refused: outside the folders you allowed")
                result = ToolResult(
                    text="refused: %s The path is outside the folders the user allowed, so nothing "
                    "was read or changed. Tell the user which folder they would need to allow; do "
                    "not try another path." % exc,
                    ok=False,
                )
            except (FileNotFoundError, NotADirectoryError) as exc:
                self.say("  stopped: %s" % exc)
                result = ToolResult(text="stopped: %s" % exc, ok=False)
            except ToolArgumentError as exc:
                self.say("  could not run that: %s" % exc)
                result = ToolResult(text="that call was not run: %s" % exc, ok=False)
            except (OSError, RuntimeError, ValueError) as exc:
                self.say("  stopped: %s" % exc)
                result = ToolResult(text="that failed: %s" % exc, ok=False)
        self.say_lines(["  " + line if line else "" for line in result.display])
        return result

    # --- one user turn ------------------------------------------------
    def ask(self, user_text: str) -> str:
        """Send one message, run whatever tools the model asks for, print the reply."""
        self.messages.append({"role": "user", "content": user_text})
        self._trim()
        last_text = ""
        for _round in range(MAX_TOOL_ROUNDS):
            try:
                message = self.llm.chat(self.messages, tools=self.schemas, max_tokens=800)
            except LLMError as exc:
                if exc.kind == "unreachable":
                    self.say_lines(
                        connection_help(self.llm.base_url, self.llm.model, exc.detail or str(exc))
                    )
                else:
                    self.say(model_help(exc, self.llm.base_url, self.llm.model))
                return last_text
            content = message.get("content")
            content = content.strip() if isinstance(content, str) else ""
            calls = parse_tool_calls(message)
            assistant: Dict[str, Any] = {"role": "assistant", "content": content}
            if message.get("tool_calls"):
                assistant["tool_calls"] = message["tool_calls"]
            self.messages.append(assistant)
            spoken = content and not any(call.source == "content" for call in calls)
            if spoken:
                self.say("deskhand > " + content if not calls else "  " + content)
                last_text = content
            if not calls:
                if not content:
                    self.say("(the model returned an empty reply; try --model with another one)")
                return last_text
            for call in calls:
                result = self.run_call(call)
                if call.source == "content":
                    # No tool_calls id to answer, so the result goes back as a note
                    # in the conversation rather than as a tool message.
                    self.messages.append(
                        {"role": "user", "content": "tool result for %s: %s" % (call.name, result.text)}
                    )
                else:
                    self.messages.append(
                        {"role": "tool", "tool_call_id": call.id, "content": result.text}
                    )
        self.say("stopping here: the model asked for tools %d times in a row." % MAX_TOOL_ROUNDS)
        return last_text

    def _trim(self) -> None:
        while len(self.messages) > HISTORY_LIMIT + 1:
            self.messages.pop(1)
        while len(self.messages) > 1 and self.messages[1].get("role") == "tool":
            self.messages.pop(1)

    # --- the bits around the conversation -----------------------------
    def greet(self) -> None:
        self.say("deskhand chat")
        self.say("  model    %s at %s" % (self.llm.model, self.llm.base_url))
        roots = ", ".join(str(r) for r in self.roots) or "none yet - run: python3 -m deskhand config allow <folder>"
        self.say("  folders  %s" % roots)
        if is_local_url(self.llm.base_url):
            self.say("  nothing leaves this machine")
        if self.dry_run:
            self.say("  dry run: plans only, nothing will be written")
        if self.assume_yes:
            self.say("  --yes: file changes will not ask. Ctrl-C if you did not mean that.")
        self.say("  /quit to leave, /help for examples")
        self.say("")

    def help_text(self) -> None:
        self.say("say what you want in plain words. for example:")
        self.say('  "what is in my Documents folder"')
        self.say('  "find the pdfs I saved this month"')
        self.say('  "move the old invoices into archive"')
        self.say('  "prepare an application for https://example.org/jobs/123"')
        self.say("")
        self.say("reading is free. anything that changes files shows you the plan and asks first.")
        self.say("it never submits an application and never stores a password.")
        self.say("/quit leaves.")


def run(
    cfg,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    assume_yes: bool = False,
    dry_run: bool = False,
) -> int:
    """Start the conversation. Returns a process exit code."""
    base, name = resolve_endpoint(cfg, model=model, base_url=base_url)
    llm = LLM(cfg.api_key or "", base, name, cfg.timeout)

    reason = llm.ping()
    if reason is not None:
        for line in connection_help(base, name, reason):
            output_fn(line)
        return 2

    session = Session(
        cfg,
        llm,
        input_fn=input_fn,
        output_fn=output_fn,
        assume_yes=assume_yes,
        dry_run=dry_run,
    )
    session.greet()
    while True:
        try:
            line = input_fn("you > ")
        except (EOFError, KeyboardInterrupt):
            session.say("")
            break
        text = str(line).strip()
        if not text:
            continue
        lowered = text.lower()
        if lowered in QUIT_WORDS:
            break
        if lowered in ("/help", "?", "help"):
            session.help_text()
            continue
        session.ask(text)
        session.say("")
    session.say("bye")
    return 0
