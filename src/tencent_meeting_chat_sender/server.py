"""Local HTTP API (standard library http.server only)."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .config import Config
from .service import SendDisabledError, SendService


def make_server(config: Config, service: SendService) -> ThreadingHTTPServer:
    handler = _make_handler(config, service)
    return ThreadingHTTPServer((config.bind_host, config.bind_port), handler)


def _make_handler(config: Config, service: SendService):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"tencent-meeting-chat-sender/{__version__}"

        # -- helpers -------------------------------------------------------
        def _send_json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            if not config.token:
                return True
            return self.headers.get("Authorization", "") == f"Bearer {config.token}"

        def _read_json_body(self) -> dict | None:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return None
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None
            return data if isinstance(data, dict) else None

        def log_message(self, format, *args):  # noqa: A002 - stdlib signature
            pass  # keep stdout clean; the CLI prints its own lines

        # -- routes ----------------------------------------------------------
        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"status": "ok", "version": __version__})
                return
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            if self.path == "/v1/status":
                self._send_json(200, service.status())
                return
            prefix = "/v1/messages/"
            if self.path.startswith(prefix):
                record = service.get(self.path[len(prefix) :])
                if record is None:
                    self._send_json(404, {"error": "message not found"})
                else:
                    self._send_json(200, record.to_dict())
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/v1/send":
                self._send_json(404, {"error": "not found"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            body = self._read_json_body()
            if body is None or not isinstance(body.get("text"), str):
                self._send_json(400, {"error": "body 必须是含 text 字符串的 JSON"})
                return
            request_id = body.get("request_id")
            if request_id is not None and not isinstance(request_id, str):
                self._send_json(400, {"error": "request_id 必须是字符串"})
                return
            try:
                record, duplicate = service.submit(body["text"], request_id=request_id)
            except SendDisabledError as exc:
                self._send_json(503, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            payload = record.to_dict()
            payload["duplicate"] = duplicate
            self._send_json(200 if duplicate else 202, payload)

    return Handler
