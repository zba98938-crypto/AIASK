from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.client import HTTPConnection

from aiask_agent.api_envelope import REMOVED_PREFIX
from aiask_agent.intents import ActionIntentStore, IntentExecutor
from aiask_agent.models.client import MockModelClient
from aiask_agent.runtime import AgentRuntime
from aiask_agent.server import build_server
from aiask_agent.sessions.store import AgentSessionStore
from aiask_agent.tool_registry import AgentToolRegistry


@contextmanager
def _server(root):
    runtime = AgentRuntime(
        model_client=MockModelClient(),
        session_store=AgentSessionStore(root / "state.sqlite3"),
        tool_registry=AgentToolRegistry(),
    )
    executor = IntentExecutor(ActionIntentStore(root / "intents.sqlite3"))
    with build_server("127.0.0.1", 0, runtime=runtime, intent_executor=executor) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server, runtime
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def _request(server, method, path, body=None, headers=None):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        assert int(response.headers["Content-Length"]) == len(data)
        if response.headers.get_content_type() == "application/json":
            data = json.loads(data)
        return response.status, response.headers, data
    finally:
        connection.close()


def test_fallback_route_order_and_nonlocal_bind_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("AIASK_AGENT_API_TOKEN", "api-test")
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "control-test")
    monkeypatch.setenv("AIASK_AGENT_CORS_ORIGINS", "http://localhost:5173")
    with _server(tmp_path) as (server, _):
        # The socket stays on loopback; only the handler's bind metadata changes.
        monkeypatch.setattr(server, "server_address", ("192.0.2.10", server.server_port))
        origin = {"Origin": "http://localhost:5173/"}
        status, headers, body = _request(server, "OPTIONS", "/v1/jobs", headers=origin)
        assert (status, body) == (204, b"")
        assert headers["Access-Control-Allow-Origin"] == "http://localhost:5173"
        assert _request(server, "GET", "/health")[0] == 200
        assert _request(server, "GET", "/health", headers={"Upgrade": "WebSocket"})[0] == 426
        for verb in ("POST", "PATCH"):
            status, _, removed = _request(server, verb, f"{REMOVED_PREFIX}/analytics", b"{")
            assert (status, removed["error_code"]) == (404, "ROUTE_REMOVED")
            status, _, invalid = _request(server, verb, "/v1/jobs", b"[]")
            assert (status, invalid["error"]["type"]) == (400, "invalid_request")
        assert _request(server, "GET", "/unknown")[0] == 404
        assert _request(server, "DELETE", "/unknown")[0] == 401
        assert _request(server, "GET", "/v1/jobs")[0] == 401
        assert _request(server, "GET", "/v1/jobs", headers={"authorization": "bEaReR api-test"})[0] == 200
        status, _, denied = _request(server, "DELETE", "/v1/jobs/missing", headers={"Authorization": "Bearer control-test"})
        assert (status, denied["error"]["message"]) == (401, "control endpoint is loopback only")


def test_fallback_user_and_mode_gates_are_request_scoped(tmp_path, monkeypatch):
    with _server(tmp_path) as (server, runtime):
        headers = {"X-AIASK-User-Id": "local"}
        path = "/v1/users/other/activity?limit=999999"
        status, _, body = _request(server, "GET", path, headers=headers)
        assert (status, body["error"]["type"]) == (503, "user_scope_forbidden")
        monkeypatch.setenv("AIASK_LOCAL_CONTROL_TOKEN", "local-test")
        assert _request(server, "GET", path, headers=headers)[0] == 401
        headers["X-AIASK-Local-Control-Token"] = "local-test"
        monkeypatch.setattr(runtime.session_store, "user_activity_summary", lambda **kwargs: kwargs)
        status, _, body = _request(server, "GET", path, headers=headers)
        assert (status, body) == (200, {"user_id": "other", "limit": 100})
        status, _, body = _request(server, "POST", "/v1/responses", b'{"mode":"hermes_full"}', headers)
        assert (status, body["error"]["type"]) == (503, "mode_unauthorized")
        assert _request(server, "POST", "/v1/chat/completions")[0] == 400
        assert runtime.session_store.list_runs() == []


def test_fallback_response_stream_and_event_resume_are_server_local(tmp_path):
    with _server(tmp_path / "one") as (one, first), _server(tmp_path / "two") as (two, second):
        data = json.dumps({"stream": True, "input": "离线测试"}, ensure_ascii=False).encode()
        status, headers, body = _request(one, "POST", "/v1/responses", data)
        assert status == 200
        assert headers.get_content_type() == "text/event-stream"
        assert headers["Cache-Control"] == "no-cache"
        assert headers["Connection"] == "close"
        assert body.endswith(b"data: [DONE]\n\n")
        assert [line for line in body.splitlines() if line.startswith(b"event:")] == [
            b"event: response.created", b"event: response.output_text.delta", b"event: response.completed",
        ]
        completed = json.loads(body.split(b"\n\n")[2].split(b"data: ")[1])
        run_id = completed["run_id"]
        assert first.session_store.get_response(completed["id"])["run_id"] == run_id
        assert second.session_store.list_runs() == []
        assert _request(two, "GET", f"/v1/runs/{run_id}")[0] == 404
        events = first.session_store.list_run_events(run_id)
        path = f"/v1/runs/{run_id}/events/stream?after=0"
        status, _, body = _request(one, "GET", path, headers={"Last-Event-ID": str(events[-1]["id"])})
        assert (status, body) == (200, b"")
        status, _, body = _request(one, "GET", path)
        assert status == 200
        assert body.startswith(f"id: {events[0]['id']}\nevent: {events[0]['event']}\ndata: ".encode())
        assert b"event: run.completed\n" in body
