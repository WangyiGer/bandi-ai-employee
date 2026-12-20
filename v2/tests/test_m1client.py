from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bandi.errors import ConflictError, M1InteractionError, NotFoundError
from bandi.m1client import HttpM1Client, StubM1Client


class Handler(BaseHTTPRequestHandler):
    routes: dict = {}
    captured: list = []
    last_headers: dict = {}

    def log_message(self, *args):  # noqa: D401
        return

    def _send(self, status: int, body: dict | bytes):
        raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        Handler.last_headers = dict(self.headers)
        Handler.captured.append(("GET", self.path, None))
        route = Handler.routes.get(("GET", self.path))
        if route is None:
            self._send(404, {"error": "not_found", "message": "no route"})
            return
        self._send(*route)

    def do_POST(self):  # noqa: N802
        Handler.last_headers = dict(self.headers)
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        Handler.captured.append(("POST", self.path, payload))
        route = Handler.routes.get(("POST", self.path))
        if route is None:
            self._send(404, {"error": "not_found", "message": "no route"})
            return
        self._send(*route)


@pytest.fixture()
def server():
    Handler.routes = {}
    Handler.captured = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", Handler
    httpd.shutdown()


def test_health(server):
    base, handler = server
    handler.routes[("GET", "/health")] = (200, {"status": "ok"})
    assert HttpM1Client(base).health()["status"] == "ok"


def test_bearer_token_is_sent(server):
    base, handler = server
    handler.routes[("GET", "/health")] = (200, {"status": "ok"})
    assert HttpM1Client(base, token="test-token").health()["status"] == "ok"
    assert handler.last_headers.get("Authorization") == "Bearer test-token"


def test_no_authorization_header_without_token(server):
    base, handler = server
    handler.routes[("GET", "/health")] = (200, {"status": "ok"})
    assert HttpM1Client(base).health()["status"] == "ok"
    assert "Authorization" not in handler.last_headers


def test_create_run_payload(server):
    base, handler = server
    handler.routes[("POST", "/runs")] = (200, {"run_id": "run-1", "status": "created"})
    client = HttpM1Client(base)
    result = client.create_run("key", "dsp-1", "coder-01", 2, 500000,
                               contract_version="v0.5.1", source="feishu", priority=5)
    assert result["run_id"] == "run-1"
    payload = handler.captured[-1][2]
    assert payload["budget_micro_usd"] == 500000
    assert payload["capability_tier"] == 2
    assert payload["priority"] == 5
    assert "capabilities" not in payload


def test_create_run_with_capabilities_and_edited_approval(server):
    base, handler = server
    handler.routes[("POST", "/runs")] = (201, {"run_id": "run-1", "status": "created"})
    handler.routes[("POST", "/approvals/run-1/resolve")] = (200, {"run_status": "running"})
    client = HttpM1Client(base)
    caps = {"tools": ["fs.read"], "read_roots": ["/workspace/project"], "egress": False}
    client.create_run("key", "dsp-1", "coder-01", 1, 1000, capabilities=caps)
    assert handler.captured[-1][2]["capabilities"] == caps
    client.resolve_approval("run-1", "apv-1", "approved", "ou_owner", "idem-1",
                            edited_args={"path": "new.log"})
    payload = handler.captured[-1][2]
    assert payload["edited_args"] == {"path": "new.log"}
    assert payload["approval_id"] == "apv-1"


def test_list_runs_returns_none_on_not_wired(server):
    base, handler = server
    handler.routes[("GET", "/runs")] = (404, {"error": "not_wired", "message": "endpoint not wired"})
    assert HttpM1Client(base).list_runs() is None


def test_list_runs_returns_array(server):
    base, handler = server
    handler.routes[("GET", "/runs?status=succeeded")] = (200, {"runs": [{"run_id": "run-1"}]})
    assert HttpM1Client(base).list_runs(status="succeeded") == [{"run_id": "run-1"}]


def test_404_raises_not_found(server):
    base, _ = server
    with pytest.raises(NotFoundError):
        HttpM1Client(base).get_run("run-missing")


def test_409_raises_conflict(server):
    base, handler = server
    handler.routes[("POST", "/runs/run-1/start")] = (409, {"error": "illegal_transition", "message": "no"})
    with pytest.raises(ConflictError) as caught:
        HttpM1Client(base).start_run("run-1", "key")
    assert caught.value.status == 409


def test_500_raises_m1_error(server):
    base, handler = server
    handler.routes[("GET", "/runs/run-1")] = (500, {"error": "boom", "message": "explode"})
    with pytest.raises(M1InteractionError) as caught:
        HttpM1Client(base).get_run("run-1")
    assert caught.value.status == 500


def test_invalid_json_raises(server):
    base, handler = server
    handler.routes[("GET", "/health")] = (200, b"<html>not json</html>")
    with pytest.raises(M1InteractionError):
        HttpM1Client(base).health()


def test_unreachable_raises():
    with pytest.raises(M1InteractionError):
        HttpM1Client("http://127.0.0.1:1", timeout=0.2).health()


def test_run_id_is_url_quoted(server):
    base, handler = server
    handler.routes[("GET", "/runs/run/with%20space")] = (200, {"run_id": "run/with space"})
    assert HttpM1Client(base).get_run("run/with space")["run_id"] == "run/with space"


def test_halt_resume_and_state(server):
    base, handler = server
    handler.routes[("POST", "/admin/halt")] = (
        200, {"changed": True, "state": {"halted": True, "operator": "ou_owner_01"}})
    handler.routes[("POST", "/admin/resume")] = (
        200, {"changed": True, "state": {"halted": False, "operator": "ou_owner_01"}})
    handler.routes[("GET", "/admin/halt")] = (200, {"halted": True, "events": 1})

    client = HttpM1Client(base_url=base, token="secret-token")
    assert client.halt("ou_owner_01", "drill")["state"]["halted"] is True
    assert client.resume("ou_owner_01")["state"]["halted"] is False
    assert client.halt_state()["events"] == 1

    posts = [item for item in handler.captured if item[0] == "POST"]
    assert posts[0] == ("POST", "/admin/halt", {"operator": "ou_owner_01", "reason": "drill"})
    assert posts[1] == ("POST", "/admin/resume", {"operator": "ou_owner_01"})
    assert handler.last_headers.get("Authorization") == "Bearer secret-token"


def test_stub_tainted_egress_requires_approval():
    client = StubM1Client()
    run_id = client.create_run("taint-key-1", "dsp-1", "coder-01", 2, 100000)["run_id"]
    client.start_run(run_id, "taint-start-1")
    first = client.tool_call(run_id, "http.get", {"url": "https://example.com/a"})
    assert first["decision"] == "allowed"
    client.ack_tool(run_id, first["attempt_no"], {"ok": True, "untrusted": True})
    second = client.tool_call(run_id, "http.get", {"url": "https://example.com/b"})
    assert second["decision"] == "approval_required"
    assert second["reason"] == "run_tainted_egress"