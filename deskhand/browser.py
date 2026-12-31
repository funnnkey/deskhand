"""The browser part: open a posting, read it, fill what it can, then stop.

It drives a real Chrome window through Playwright, headed by default so you can
watch every step. It takes a screenshot before and after filling, and it never
clicks a submit button: the last step is always yours.

Logins live in a local browser profile folder (~/.deskhand/browser-profile),
the same way Chrome keeps them. deskhand never reads or stores a password.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import jobs

FIELD_HINTS: Dict[str, List[str]] = {
    "full_name": ["full name", "your name", "candidate name", "first name", "name"],
    "email": ["e-mail", "email", "email address", "mail id"],
    "phone": ["phone", "mobile", "contact number", "whatsapp", "telephone"],
    "city": ["current city", "city", "location", "current location", "address"],
    "links.linkedin": ["linkedin"],
    "links.github": ["github"],
    "cover_note": ["cover letter", "message", "why do you want", "about you", "anything else"],
}

SKIP_TYPES = {"hidden", "password", "submit", "button", "checkbox", "radio", "file", "search", "reset"}
SUBMIT_WORDS = re.compile(r"^(submit|apply now|apply|send application|finish|confirm)", re.I)

COLLECT_JS = """
() => {
  const els = Array.from(document.querySelectorAll('input, textarea, select'));
  return els.map((el, i) => {
    el.setAttribute('data-dh', String(i));
    let label = '';
    if (el.id) {
      const l = document.querySelector('label[for="' + el.id + '"]');
      if (l) label = l.innerText || '';
    }
    if (!label && el.closest('label')) label = el.closest('label').innerText || '';
    return {
      index: i,
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || '').toLowerCase(),
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || '',
      aria: el.getAttribute('aria-label') || '',
      label: (label || '').trim().slice(0, 140),
      visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
    };
  });
}
"""


READ_JS = """
() => Array.from(document.querySelectorAll('[data-dh]')).map(el => ({
  index: Number(el.getAttribute('data-dh')),
  value: (el.value || '').slice(0, 200)
}))
"""


class BrowserNotInstalled(RuntimeError):
    pass


def _import_playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise BrowserNotInstalled(
            "the browser part needs Playwright, which is not installed.\n"
            "  pip install -r requirements-browser.txt\n"
            "  python -m playwright install chromium\n"
            "The file commands and `deskhand jobs prepare` work without it."
        )
    return sync_playwright


def descriptor_text(field: Dict[str, object]) -> str:
    return " ".join(
        str(field.get(key) or "") for key in ("label", "name", "id", "placeholder", "aria")
    ).lower()


def score_field(field: Dict[str, object], answer_key: str) -> int:
    haystack = descriptor_text(field)
    score = 0
    for phrase in FIELD_HINTS.get(answer_key, []):
        if phrase in haystack:
            score += len(phrase)
    return score


def match_fields(
    fields: List[Dict[str, object]], answers: Dict[str, object]
) -> Dict[int, Tuple[str, str]]:
    """Pick one visible field per answer we can fill. Pure, so it is testable."""
    candidates = []
    for field in fields:
        if not field.get("visible"):
            continue
        if str(field.get("type") or "").lower() in SKIP_TYPES:
            continue
        if str(field.get("tag") or "") not in ("input", "textarea", "select"):
            continue
        for key in FIELD_HINTS:
            score = score_field(field, key)
            if score:
                candidates.append((score, key, int(field["index"])))

    candidates.sort(reverse=True)
    chosen: Dict[int, Tuple[str, str]] = {}
    used_keys = set()
    for score, key, index in candidates:
        if key in used_keys or index in chosen:
            continue
        value = _value_for(answers, key)
        if not value:
            continue
        chosen[index] = (key, value)
        used_keys.add(key)
    return chosen


def _value_for(answers: Dict[str, object], key: str) -> str:
    if key.startswith("links."):
        links = answers.get("links") or {}
        return str(links.get(key.split(".", 1)[1], "") or "")
    value = answers.get(key, "")
    if isinstance(value, (list, dict)):
        return ""
    return str(value or "")


MODEL_FIELD_SYSTEM = (
    "You map web form fields to a candidate's stored details. Return only JSON. "
    "Use only these answer keys: full_name, email, phone, city, links.linkedin, "
    "links.github, cover_note. Omit any field you are not sure about."
)

MODEL_FIELD_PROMPT = """These are the fields on an application form:

{fields}

Return JSON of the shape {{"map": [{{"index": 3, "key": "email"}}]}}."""


def model_field_map(llm, fields: List[Dict[str, object]]) -> Dict[int, str]:
    if not llm.available:
        return {}
    compact = [
        {
            "index": f["index"],
            "label": f.get("label", ""),
            "name": f.get("name", ""),
            "placeholder": f.get("placeholder", ""),
            "type": f.get("type", ""),
        }
        for f in fields
        if f.get("visible") and str(f.get("type")) not in SKIP_TYPES
    ]
    if not compact:
        return {}
    try:
        data = llm.complete_json(
            MODEL_FIELD_SYSTEM,
            MODEL_FIELD_PROMPT.format(fields=json.dumps(compact, indent=2)[:6000]),
            max_tokens=400,
        )
    except Exception:
        return {}
    out: Dict[int, str] = {}
    for item in data.get("map") or []:
        try:
            index = int(item["index"])
            key = str(item["key"])
        except (KeyError, TypeError, ValueError):
            continue
        if key in FIELD_HINTS:
            out[index] = key
    return out


def _find_apply_link(page) -> bool:
    for handle in page.locator("a").all()[:200]:
        try:
            text = (handle.inner_text() or "").strip()
        except Exception:
            continue
        if text and re.search(r"apply", text, re.I):
            try:
                handle.click(timeout=4000)
                page.wait_for_load_state("domcontentloaded", timeout=15000)
                return True
            except Exception:
                return False
    return False


def run(
    url: str,
    cfg,
    llm,
    profile: Dict[str, object],
    cv_path: Optional[str] = None,
    dry_run: bool = False,
    headless: bool = False,
    keep_open: bool = True,
    timeout: float = 45.0,
) -> Dict[str, object]:
    """Open the posting, draft the application, fill the form, stop before submit."""
    sync_playwright = _import_playwright()
    out_dir = cfg.applications_dir / ("live-%s" % jobs.slugify(url)[:40])
    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)

    report: Dict[str, object] = {"url": url, "screenshots": [], "filled": [], "left_blank": []}

    with sync_playwright() as pw:
        profile_dir = Path(cfg.browser_profile)
        profile_dir.mkdir(parents=True, exist_ok=True)
        context = pw.chromium.launch_persistent_context(
            str(profile_dir),
            headless=headless,
            viewport={"width": 1280, "height": 900},
            args=["--disable-features=AutofillServerCommunication,AutofillEnableAccountWalletStorage"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(int(timeout * 1000))

        page.goto(url, wait_until="domcontentloaded")
        title = page.title()
        text = page.inner_text("body")[:20000]

        shot = out_dir / "01-posting.png"
        if not dry_run:
            page.screenshot(path=str(shot), full_page=True)
            report["screenshots"].append(str(shot))

        bundle = jobs.prepare_text(text, url, cfg, llm, profile=profile, dry_run=dry_run, title=title)
        report["bundle"] = bundle
        answers = bundle["answers"]

        fields = page.evaluate(COLLECT_JS)
        fillable = [f for f in fields if f.get("visible") and str(f.get("type")) not in SKIP_TYPES]
        if not fillable:
            if _find_apply_link(page):
                page.wait_for_timeout(1500)
                fields = page.evaluate(COLLECT_JS)
                shot = out_dir / "02-application-form.png"
                if not dry_run:
                    page.screenshot(path=str(shot), full_page=True)
                    report["screenshots"].append(str(shot))

        chosen = match_fields(fields, answers)
        if not chosen:
            extra = model_field_map(llm, fields)
            for index, key in extra.items():
                value = _value_for(answers, key)
                if value:
                    chosen[index] = (key, value)

        if dry_run:
            report["plan"] = {str(i): key for i, (key, _) in chosen.items()}
            report["fields"] = fields
            context.close()
            return report

        for index, (key, value) in sorted(chosen.items()):
            try:
                locator = page.locator('[data-dh="%d"]' % index)
                locator.fill(value, timeout=5000)
                report["filled"].append({"field": key, "value": value})
            except Exception as exc:
                report["left_blank"].append({"field": key, "reason": str(exc)[:120]})

        if cv_path:
            file_inputs = page.locator('input[type="file"]')
            if file_inputs.count():
                try:
                    file_inputs.first.set_input_files(cv_path)
                    report["filled"].append({"field": "cv upload", "value": cv_path})
                except Exception as exc:
                    report["left_blank"].append({"field": "cv upload", "reason": str(exc)[:120]})

        # Drop focus so the browser's own autofill popup does not sit over the
        # screenshot, then read the values back out of the page, so the report shows what is
        # actually in the form rather than what we asked for.
        try:
            page.keyboard.press("Escape")
            page.evaluate(
                "() => { const el = document.activeElement;"
                " if (el && el.blur) el.blur();"
                " document.querySelectorAll('textarea').forEach(t => { t.scrollTop = 0; }); }"
            )
            page.wait_for_timeout(400)
        except Exception:
            pass
        report["verified"] = page.evaluate(READ_JS)

        shot = out_dir / "03-filled.png"
        page.screenshot(path=str(shot), full_page=True)
        report["screenshots"].append(str(shot))

        buttons = []
        for handle in page.locator('button, input[type="submit"]').all()[:50]:
            try:
                label = (handle.inner_text() or handle.get_attribute("value") or "").strip()
            except Exception:
                label = ""
            if label and SUBMIT_WORDS.search(label):
                buttons.append(label)
        report["submit_buttons_not_clicked"] = buttons
        report["submitted"] = False

        if keep_open and sys.stdin.isatty() and not headless:
            print("")
            print("The browser is still open. Check the form, finish it yourself, then come back.")
            try:
                input("Press Enter to close the browser... ")
            except EOFError:
                pass
        context.close()

    return report
