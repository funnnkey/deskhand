"""A stand-in for Ollama: an OpenAI-compatible endpoint that replays a script.

The chat loop talks to this over real HTTP in the tests, so the request shape,
the tool schemas and the replies all go through the same code they would on a
machine with a model running.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep the test output clean
        return

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            self._send(200, {"object": "list", "data": [{"id": self.server.model_name}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        self.server.requests.append(
            {"path": self.path, "headers": dict(self.headers), "body": payload}
        )
        code, body = self.server.next_response(payload)
        self._send(code, body)


class FakeModelServer:
    """Serves scripted assistant messages, one per chat-completions request."""

    def __init__(self, script=None, model_name: str = "test-model"):
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.requests = []
        self._httpd.script = list(script or [])
        self._httpd.model_name = model_name
        self._httpd.next_response = self._next_response
        self._thread = None

    # --- lifecycle ---------------------------------------------------
    def start(self) -> "FakeModelServer":
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def __enter__(self) -> "FakeModelServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # --- what the model says -----------------------------------------
    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return "http://%s:%d/v1" % (host, port)

    @property
    def requests(self):
        return self._httpd.requests

    @property
    def script(self):
        return self._httpd.script

    def push(self, message: dict) -> None:
        self._httpd.script.append(message)

    def _next_response(self, payload: dict):
        script = self._httpd.script
        if not script:
            return 200, self._completion({"role": "assistant", "content": "(the scripted replies ran out)"})
        item = script.pop(0)
        if callable(item):
            item = item(payload)
        if isinstance(item, str):
            item = {"role": "assistant", "content": item}
        if isinstance(item, dict) and "__http_error__" in item:
            return int(item["__http_error__"]), item.get("body") or {
                "error": {"message": "model not found", "type": "api_error"}
            }
        return 200, self._completion(item)

    def _completion(self, message: dict) -> dict:
        return {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "model": self._httpd.model_name,
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        }


# --- helpers for writing scripts -------------------------------------------

def tool_call(name: str, arguments: dict, call_id: str = "call-1") -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


def say(text: str) -> dict:
    return {"role": "assistant", "content": text}


def http_error(status: int, message: str = "model not found") -> dict:
    """Make the next reply an HTTP error, the way Ollama answers an unpulled model."""
    return {"__http_error__": status, "body": {"error": {"message": message, "type": "api_error"}}}
