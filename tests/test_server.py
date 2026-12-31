import json
import threading
import urllib.error
import urllib.request

import pytest

from tencent_meeting_chat_sender.backends import FakeBackend
from tencent_meeting_chat_sender.config import Config
from tencent_meeting_chat_sender.server import make_server
from tencent_meeting_chat_sender.service import SendService


@pytest.fixture()
def api():
    config = Config(bind_host="127.0.0.1", bind_port=0, token="secret-token",
                    min_send_interval_seconds=0)
    backend = FakeBackend(window_found=True, panel_state="open")
    service = SendService(config, backend)
    service.start()
    server = make_server(config, service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base, backend, service
    server.shutdown()
    server.server_close()
    service.stop()


def request(base, method, path, body=None, token="secret-token"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def test_health_open_without_token(api):
    base, _backend, _service = api
    code, payload = request(base, "GET", "/health", token=None)
    assert code == 200
    assert payload["status"] == "ok"


def test_auth_required(api):
    base, _backend, _service = api
    code, _ = request(base, "GET", "/v1/status", token=None)
    assert code == 401
    code, _ = request(base, "POST", "/v1/send", {"text": "hi"}, token="wrong")
    assert code == 401


def test_send_and_query_status(api):
    base, backend, service = api
    code, payload = request(base, "POST", "/v1/send",
                            {"text": "大家好", "request_id": "r-1"})
    assert code == 202
    assert payload["status"] in ("queued", "sending", "sent")
    message_id = payload["message_id"]

    service.wait_for(message_id, timeout=10)
    code, payload = request(base, "GET", f"/v1/messages/{message_id}")
    assert code == 200
    assert payload["status"] == "sent"
    assert payload["verification"] == "verified_input_cleared"
    assert backend.sent == ["大家好"]

    # Idempotent replay returns the same message, no second send.
    code, payload = request(base, "POST", "/v1/send",
                            {"text": "大家好", "request_id": "r-1"})
    assert code == 200
    assert payload["duplicate"] is True
    assert payload["message_id"] == message_id
    assert backend.sent == ["大家好"]


def test_status_endpoint(api):
    base, _backend, _service = api
    code, payload = request(base, "GET", "/v1/status")
    assert code == 200
    assert payload["backend"] == "fake"
    assert payload["window_found"] is True
    assert payload["panel_state"] == "open"
    assert payload["send_enabled"] is True


def test_bad_requests(api):
    base, _backend, _service = api
    code, _ = request(base, "POST", "/v1/send", {"nope": 1})
    assert code == 400
    code, _ = request(base, "POST", "/v1/send", {"text": "  "})
    assert code == 400
    code, _ = request(base, "GET", "/v1/messages/does-not-exist")
    assert code == 404


def test_kill_switch_returns_503():
    config = Config(bind_host="127.0.0.1", bind_port=0, send_enabled=False,
                    min_send_interval_seconds=0)
    service = SendService(config, FakeBackend())
    service.start()
    server = make_server(config, service)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        code, payload = request(base, "POST", "/v1/send", {"text": "hi"}, token=None)
        assert code == 503
        assert "send_enabled" in payload["error"]
    finally:
        server.shutdown()
        server.server_close()
        service.stop()
