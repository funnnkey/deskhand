"""The only code that talks to a model.

The API key comes from the environment (DESKHAND_API_KEY). It is never written
to disk, never logged, and redacted from any error message this module raises.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 60.0):
        self.api_key = api_key or ""
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def _redact(self, text: str) -> str:
        if not self.api_key:
            return text
        return text.replace(self.api_key, "[redacted]")

    def complete(self, system: str, user: str, max_tokens: int = 900) -> str:
        if not self.available:
            raise LLMError(
                "no API key set. Set DESKHAND_API_KEY in your shell first "
                "(see README). Without a key, deskhand still runs its local "
                "file commands and its offline job-posting reader."
            )
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens,
            "temperature": 0.2,
        }
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.api_key,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise LLMError("model request failed (%s): %s" % (exc.code, self._redact(detail)))
        except urllib.error.URLError as exc:
            raise LLMError("could not reach the model endpoint: %s" % exc.reason)
        except json.JSONDecodeError:
            raise LLMError("the model endpoint returned something that is not JSON")

        try:
            return body["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError):
            raise LLMError("unexpected response shape from the model endpoint")

    def complete_json(self, system: str, user: str, max_tokens: int = 900) -> dict:
        raw = self.complete(system, user, max_tokens=max_tokens)
        return extract_json(raw)


def extract_json(raw: str) -> dict:
    """Pull the first JSON object out of a model reply."""
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise LLMError("the model did not return JSON")
    try:
        return json.loads(raw[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError("the model returned invalid JSON: %s" % exc)
