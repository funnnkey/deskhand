"""Job applications: read a posting, pull out the facts, draft a note.

This module never submits anything. It fetches the posting you point it at,
writes a folder with the posting, the extracted facts, a draft cover note and
the answers you would paste into a form, then stops. Sending is yours.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional

from .llm import LLM, LLMError

USER_AGENT = "deskhand/0.1 (+https://github.com/funnnkey/deskhand)"

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+91[\s-]?)?[6-9]\d{9}\b")
DEADLINE_RE = re.compile(
    r"(?:last date|deadline|apply by|closing date|applications close)[^.\n]{0,80}", re.I
)
APPLY_RE = re.compile(
    r"(?:how to apply|to apply|apply (?:here|via|through|at)|send (?:your )?(?:cv|resume)"
    r"|email (?:your )?(?:cv|resume)|whatsapp)[^.\n]{0,160}", re.I
)
REQUIREMENT_RE = re.compile(
    r"(qualification|eligib|requirement|experience|skills?|candidates? (?:should|must))", re.I
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self._skip = 0
        self.chunks: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        elif tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "section"):
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data.strip() + " "
            return
        if self._skip:
            return
        text = data.strip()
        if text:
            self.chunks.append(text + " ")

    def text(self) -> str:
        raw = "".join(self.chunks)
        raw = re.sub(r"[ \t]+", " ", raw)
        raw = re.sub(r"\n\s*\n+", "\n\n", raw)
        return raw.strip()


def html_to_text(html: str) -> tuple:
    parser = _TextExtractor()
    parser.feed(html)
    return parser.title.strip(), parser.text()


def fetch_posting(url: str, timeout: float = 20.0, max_bytes: int = 3_000_000) -> Dict[str, object]:
    """Fetch a public job posting and return its readable text."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(max_bytes)
            charset = response.headers.get_content_charset() or "utf-8"
            content_type = response.headers.get_content_type()
            final_url = response.geturl()
    except urllib.error.HTTPError as exc:
        raise RuntimeError("the posting returned HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        raise RuntimeError("could not reach %s: %s" % (url, exc.reason))

    body = raw.decode(charset, "replace")
    if content_type == "application/pdf" or url.lower().endswith(".pdf"):
        return {"url": url, "final_url": final_url, "title": "", "text": body[:0], "pdf": True}
    title, text = html_to_text(body)
    return {"url": url, "final_url": final_url, "title": title, "text": text, "pdf": False}


def slugify(text: str, fallback: str = "application") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return cleaned[:60] or fallback


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if len(line) > 3:
            return line[:120]
    return ""


def heuristic_extract(title: str, text: str, url: str) -> Dict[str, object]:
    """What can be read straight off the page, with no model involved."""
    lines = [ln.strip(" -*\u2022\t") for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]

    requirements = []
    for line in lines:
        if REQUIREMENT_RE.search(line) and 20 <= len(line) <= 300:
            if line not in requirements:
                requirements.append(line)
    requirements = requirements[:8]

    apply_line = ""
    match = APPLY_RE.search(text)
    if match:
        apply_line = match.group(0).strip()

    deadline = ""
    match = DEADLINE_RE.search(text)
    if match:
        deadline = match.group(0).strip()

    emails = sorted(set(EMAIL_RE.findall(text)))[:5]
    phones = sorted(set(PHONE_RE.findall(text)))[:5]

    role = _first_line(title) or _first_line(text)
    org = ""
    if " at " in title.lower():
        org = title.lower().split(" at ", 1)[1].strip(" -|")
    elif " - " in title:
        org = title.split(" - ")[-1].strip()

    if org and role.lower().endswith(" - " + org.lower()):
        role = role[: -(len(org) + 3)].strip()

    return {
        "role": role,
        "organisation": org,
        "location": "",
        "salary": "",
        "requirements": requirements,
        "how_to_apply": apply_line,
        "deadline": deadline,
        "emails": emails,
        "phones": phones,
        "source_url": url,
    }


EXTRACT_SYSTEM = (
    "You read job postings and return only JSON. Use only facts that appear in "
    "the posting. If a field is not stated, use an empty string or an empty list. "
    "Never invent a requirement, a salary, a deadline or a contact."
)

EXTRACT_PROMPT = """Posting title: {title}
Posting URL: {url}

Posting text:
---
{text}
---

Return one JSON object with exactly these keys:
role, organisation, location, salary, requirements (list of short strings),
how_to_apply (how a candidate is told to apply), deadline, emails (list),
phones (list)."""


def llm_extract(llm: LLM, title: str, text: str, url: str) -> Dict[str, object]:
    data = llm.complete_json(
        EXTRACT_SYSTEM,
        EXTRACT_PROMPT.format(title=title, url=url, text=text[:12000]),
        max_tokens=700,
    )
    base = heuristic_extract(title, text, url)
    for key in ("role", "organisation", "location", "salary", "how_to_apply", "deadline"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            base[key] = value.strip()
    for key in ("requirements", "emails", "phones"):
        value = data.get(key)
        if isinstance(value, list) and value:
            base[key] = [str(v).strip() for v in value if str(v).strip()]
    return base


DRAFT_SYSTEM = (
    "You write short, specific application messages. Plain English, no flattery, "
    "no invented experience, no claims that are not in the candidate's profile. "
    "Under 180 words. Sign with the candidate's name."
)

DRAFT_PROMPT = """Write a cover note for this role.

Role: {role}
Organisation: {organisation}
Requirements the posting lists: {requirements}
How they want applications: {how_to_apply}

Candidate profile (the only facts you may use):
{profile}

Return the message body only, ready to paste into an email or a form."""


def profile_template() -> Dict[str, object]:
    return {
        "full_name": "",
        "email": "",
        "phone": "",
        "city": "",
        "links": {"linkedin": "", "github": "", "portfolio": ""},
        "headline": "",
        "summary": "",
        "education": [],
        "experience": [],
        "skills": [],
        "languages": [],
        "notice_period": "",
        "willing_to_relocate": "",
    }


def load_profile(path: Path) -> Dict[str, object]:
    if not Path(path).exists():
        return profile_template()
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    base = profile_template()
    base.update(data)
    return base


def save_profile(path: Path, data: Dict[str, object]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    return path


def profile_as_text(profile: Dict[str, object]) -> str:
    lines = []
    for key in ("full_name", "headline", "city", "email", "phone", "notice_period", "willing_to_relocate"):
        if profile.get(key):
            lines.append("%s: %s" % (key.replace("_", " ").title(), profile[key]))
    links = profile.get("links") or {}
    for name, value in links.items():
        if value:
            lines.append("%s: %s" % (name.title(), value))
    if profile.get("summary"):
        lines.append("Summary: %s" % profile["summary"])
    for block in ("education", "experience"):
        items = profile.get(block) or []
        if items:
            lines.append(block.title() + ":")
            for item in items:
                if isinstance(item, dict):
                    lines.append("  - " + "; ".join(str(v) for v in item.values() if v))
                else:
                    lines.append("  - %s" % item)
    for block in ("skills", "languages"):
        items = profile.get(block) or []
        if items:
            lines.append("%s: %s" % (block.title(), ", ".join(str(i) for i in items)))
    return "\n".join(lines)


def template_note(profile: Dict[str, object], extracted: Dict[str, object]) -> str:
    name = profile.get("full_name") or "[your name]"
    role = extracted.get("role") or "the role"
    org = extracted.get("organisation") or ""
    headline = profile.get("headline") or ""
    summary = profile.get("summary") or ""
    parts = ["Dear %s," % (org or "Sir or Madam"), ""]
    parts.append("I would like to apply for %s." % role)
    if headline:
        parts.append("I am %s." % headline)
    if summary:
        parts.append(summary)
    requirements = extracted.get("requirements") or []
    if requirements:
        parts.append("Against what you have asked for: %s." % requirements[0].rstrip("."))
    parts.append("My CV is attached, and I can share anything else you need.")
    parts += ["", "Regards,", name, str(profile.get("phone") or ""), str(profile.get("email") or "")]
    return "\n".join(part for part in parts if part is not None).strip()


def draft_note(llm: LLM, profile: Dict[str, object], extracted: Dict[str, object]) -> str:
    if not llm.available:
        return template_note(profile, extracted)
    prompt = DRAFT_PROMPT.format(
        role=extracted.get("role") or "the role",
        organisation=extracted.get("organisation") or "",
        requirements="; ".join(extracted.get("requirements") or []) or "not stated",
        how_to_apply=extracted.get("how_to_apply") or "not stated",
        profile=profile_as_text(profile) or "not filled in yet",
    )
    return llm.complete(DRAFT_SYSTEM, prompt, max_tokens=500).strip()


def form_answers(profile: Dict[str, object], extracted: Dict[str, object], note: str) -> Dict[str, object]:
    """The values you would paste into a typical application form."""
    return {
        "full_name": profile.get("full_name", ""),
        "email": profile.get("email", ""),
        "phone": profile.get("phone", ""),
        "city": profile.get("city", ""),
        "current_role": (profile.get("experience") or [{}])[0].get("title", "")
        if profile.get("experience")
        else "",
        "education": profile.get("education", []),
        "skills": profile.get("skills", []),
        "links": profile.get("links", {}),
        "notice_period": profile.get("notice_period", ""),
        "willing_to_relocate": profile.get("willing_to_relocate", ""),
        "role_applied_for": extracted.get("role", ""),
        "organisation": extracted.get("organisation", ""),
        "how_they_want_it": extracted.get("how_to_apply", ""),
        "contact_email": (extracted.get("emails") or [""])[0],
        "contact_phone": (extracted.get("phones") or [""])[0],
        "cover_note": note,
    }


def prepare_text(
    text: str,
    url: str,
    cfg,
    llm: LLM,
    profile: Optional[Dict[str, object]] = None,
    dry_run: bool = False,
    title: str = "",
) -> Dict[str, object]:
    """Draft an application from posting text you already have."""
    profile = profile if profile is not None else load_profile(cfg.profile_path)
    extracted = heuristic_extract(title, text, url)
    used_model = False
    if llm.available:
        try:
            extracted = llm_extract(llm, title, text, url)
            used_model = True
        except LLMError as exc:
            extracted["model_note"] = str(exc)

    note = draft_note(llm, profile, extracted)
    answers = form_answers(profile, extracted, note)

    folder = cfg.applications_dir / ("%s-%s" % (
        date.today().isoformat(),
        slugify("%s %s" % (extracted.get("organisation") or "", extracted.get("role") or title)),
    ))

    result = {
        "url": url,
        "title": title,
        "extracted": extracted,
        "cover_note": note,
        "answers": answers,
        "folder": str(folder),
        "used_model": used_model,
        "submitted": False,
    }
    if dry_run:
        result["written"] = False
        return result

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "posting.md").write_text(
        "# %s\n\nSource: %s\n\n%s\n" % (title or "Job posting", url, text), encoding="utf-8"
    )
    (folder / "extracted.json").write_text(json.dumps(extracted, indent=2) + "\n", encoding="utf-8")
    (folder / "cover-note.md").write_text(note + "\n", encoding="utf-8")
    (folder / "answers.json").write_text(json.dumps(answers, indent=2) + "\n", encoding="utf-8")
    (folder / "NEXT-STEPS.txt").write_text(
        "deskhand prepared this folder and stopped. Nothing has been sent.\n\n"
        "1. Read cover-note.md and make it sound like you.\n"
        "2. Open the posting: %s\n" % url
        + "3. Apply the way the posting asks: %s\n"
        % (extracted.get("how_to_apply") or "see the posting")
        + "4. Paste from answers.json into the form, attach your CV, and submit.\n",
        encoding="utf-8",
    )
    result["written"] = True
    return result


def prepare(
    url: str,
    cfg,
    llm: LLM,
    profile: Optional[Dict[str, object]] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    """Fetch a posting with plain HTTP and write an application folder."""
    posting = fetch_posting(url)
    if posting.get("pdf"):
        raise RuntimeError(
            "that link is a PDF; save its text to a file and pass it in with --posting-text"
        )
    return prepare_text(
        str(posting["text"]),
        url,
        cfg,
        llm,
        profile=profile,
        dry_run=dry_run,
        title=str(posting["title"]),
    )
