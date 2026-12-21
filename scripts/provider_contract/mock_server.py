from __future__ import annotations

import json
import threading
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .fixture_tool import SAMPLE_LINE, SAMPLE_PATH, TOOL_NAME

CALL_ID = "call-fixture-1"
STATE_ID = "state-fixture-1"
TOKEN_A = "synthetic-access-token-1"
TOKEN_B = "synthetic-access-token-2"


@dataclass
class RecordedRequest:
    path: str
    headers: dict[str, str]
    body: bytes

    def header(self, name: str) -> str:
        wanted = name.lower()
        for key, value in self.headers.items():
            if key.lower() == wanted:
                return value
        return ""

    def json_body(self) -> dict[str, Any]:
        payload = json.loads(self.body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise AssertionError("chat body must be an object")
        return payload

    def form_body(self) -> dict[str, list[str]]:
        return urllib.parse.parse_qs(self.body.decode("utf-8"))


@dataclass
class Script:
    mode: str
    wire: str
    records: list[RecordedRequest] = field(default_factory=list)
    oauth_count: int = 0
    chat_count: int = 0

    def handle(self, path: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
        self.records.append(RecordedRequest(path=path, headers=headers, body=body))
        if path.rstrip("/").endswith("/oauth"):
            return self._oauth(headers)
        if path.rstrip("/").endswith("/chat/completions"):
            return self._chat(headers, body)
        return 404, {"message": "not found"}

    def _oauth(self, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        self.oauth_count += 1
        if self.mode == "auth_error":
            # Echo the header so the probe has to redact a body that contains the key.
            return 401, {"status": 401, "message": headers.get("Authorization", "")}
        if self.mode == "refresh_rejected" and self.oauth_count > 1:
            return 401, {"status": 401, "message": "Unauthorized"}
        token = TOKEN_A if self.oauth_count == 1 else TOKEN_B
        return 200, {"access_token": token, "expires_at": 1893456000}

    def _chat(self, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
        self.chat_count += 1
        payload = json.loads(body.decode("utf-8"))
        if self.wire == "gigachat_functions" and ("tools" in payload or "tool_choice" in payload):
            return 400, {"message": "GigaChat function contract does not use tools"}
        if self.mode == "expired_then_ok" and self.chat_count == 1:
            return 401, {"status": 401, "message": "Unauthorized", "echo": headers.get("Authorization", "")}
        if self.mode == "expired_twice":
            return 401, {"status": 401, "message": "Unauthorized", "echo": headers.get("Authorization", "")}
        if self.mode == "refresh_rejected" and self.chat_count == 1:
            return 401, {"status": 401, "message": "Unauthorized", "echo": headers.get("Authorization", "")}
        if self.mode == "unknown_tool":
            return 200, self._tool_call(name="drop_configuration")
        if self._has_tool_result(payload):
            return 200, self._final(payload)
        return 200, self._tool_call(name=TOOL_NAME)

    def _has_tool_result(self, payload: dict[str, Any]) -> bool:
        messages = payload.get("messages")
        if not isinstance(messages, list):
            return False
        return any(isinstance(item, dict) and item.get("role") == "function" for item in messages)

    def _tool_call(self, *, name: str) -> dict[str, Any]:
        return {
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "function_call",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "functions_state_id": STATE_ID,
                        "function_call": {
                            "id": CALL_ID,
                            "name": name,
                            "arguments": {"path": SAMPLE_PATH, "line": SAMPLE_LINE},
                        },
                    },
                }
            ],
            "model": "GigaChat",
            "object": "chat.completion",
        }

    def _final(self, payload: dict[str, Any]) -> dict[str, Any]:
        evidence = self._evidence_from_function_message(payload)
        return {
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": evidence, "functions_state_id": STATE_ID},
                }
            ],
            "model": "GigaChat",
            "object": "chat.completion",
        }

    def _evidence_from_function_message(self, payload: dict[str, Any]) -> str:
        messages = payload.get("messages")
        if not isinstance(messages, list):
            return "MISSING"
        for item in messages:
            if isinstance(item, dict) and item.get("role") == "function":
                try:
                    parsed = json.loads(str(item.get("content", "")))
                except json.JSONDecodeError:
                    return "MISSING"
                if not isinstance(parsed, dict):
                    return "MISSING"
                return (
                    f"owner={parsed.get('owner')}\n"
                    f"path={parsed.get('path')}\n"
                    f"line={parsed.get('line')}\n"
                    f"text={parsed.get('text')}"
                )
        return "MISSING"


class MockServer:
    def __init__(self, mode: str, wire: str) -> None:
        self.script = Script(mode=mode, wire=wire)
        script = self.script

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                headers = dict(self.headers.items())
                status, payload = script.handle(self.path, headers, raw)
                encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: object) -> None:
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        self.port = int(self._httpd.server_address[1])

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2)
