"""The only code that talks to a model.

The API key comes from the environment (DESKHAND_API_KEY). It is never written
to disk, never logged, and redacted from any error message this module raises.

A local endpoint (Ollama on localhost) needs no key, so `available` is true for
a loopback URL even when no key is set.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"}


class LLMError(RuntimeError):
    """A model call failed. `kind` says which part, so callers can explain it."""

    def __init__(
        self,
        message: str,
        kind: str = "error",
        status: Optional[int] = None,
        detail: Optional[str] = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.detail = detail


def is_local_url(url: str) -> bool:
    """True when the endpoint is on this machine, where no key is needed."""
    try:
        host = (urllib.parse.urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return False
    return host in LOCAL_HOSTS


class LLM:
    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 60.0):
        self.api_key = api_key or ""
        self.base_url = (base_url or "").rstrip("/")
        self.model = model
        self.timeout = timeout

    @property
    def available(self) -> bool:
        return bool(self.api_key) or is_local_url(self.base_url)

    def _redact(self, text: str) -> str:
        if not self.api_key:
            return text
        return text.replace(self.api_key, "[redacted]")

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        return headers

    def ping(self, timeout: float = 3.0) -> Optional[str]:
        """Return None when something answers at the endpoint, else a short reason.

        A 401 or a 404 still means the server is up, so only a connection
        failure counts as unreachable.
        """
        try:
            request = urllib.request.Request(self.base_url + "/models", headers=self._headers())
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read(64)
            return None
        except urllib.error.HTTPError:
            return None
        except urllib.error.URLError as exc:
            return str(exc.reason)
        except OSError as exc:
            return str(exc)

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: int = 900,
        temperature: float = 0.2,
    ) -> Dict[str, Any]:
        """One turn of an OpenAI-compatible chat completion.

        Returns the assistant message dict as the server sent it, which may hold
        `content`, `tool_calls`, or both.
        """
        if not self.available:
            raise LLMError(
                "no API key set. Set DESKHAND_API_KEY in your shell first "
                "(see README). Without a key, deskhand still runs its local "
                "file commands and its offline job-posting reader.",
                kind="no-key",
            )
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=data,
            method="POST",
            headers=self._headers(),
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise LLMError(
                "model request failed (%s): %s" % (exc.code, self._redact(detail)),
                kind="http",
                status=exc.code,
            )
        except urllib.error.URLError as exc:
            raise LLMError(
                "could not reach the model endpoint at %s: %s" % (self.base_url, exc.reason),
                kind="unreachable",
                detail=str(exc.reason),
            )
        except json.JSONDecodeError:
            raise LLMError("the model endpoint returned something that is not JSON", kind="shape")

        try:
            message = body["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("unexpected response shape from the model endpoint", kind="shape")
        if not isinstance(message, dict):
            raise LLMError("unexpected response shape from the model endpoint", kind="shape")
        return message

    def complete(self, system: str, user: str, max_tokens: int = 900) -> str:
        message = self.chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            temperature=0.2,
        )
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LLMError("the model returned an empty reply", kind="shape")
        return content.strip()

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
