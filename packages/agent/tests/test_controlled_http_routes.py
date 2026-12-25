"""Exercise legacy request framing with an in-memory HTTP stream and no listening socket."""

from __future__ import annotations

import io
import json
from http.server import ThreadingHTTPServer

import pytest

from aiask_agent.intents import ActionIntentStore, IntentExecutor
from aiask_agent.models.client import MockModelClient
from aiask_agent.runtime import AgentRuntime
from aiask_agent.server import build_server
from aiask_agent.sessions.store import AgentSessionStore
from aiask_agent.tool_registry import AgentToolRegistry


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "control")
    monkeypatch.setenv("AIASK_AGENT_ENABLE_HERMES_FULL", "1")
    registry = AgentToolRegistry()
    runtime = AgentRuntime(
        model_client=MockModelClient(),
        session_store=AgentSessionStore(tmp_path / "state.sqlite"),
        tool_registry=registry,
    )
    intents = ActionIntentStore(tmp_path / "intents.sqlite")

    def no_socket(server, address, handler):
        server.server_address = address
        server.RequestHandlerClass = handler

    monkeypatch.setattr(ThreadingHTTPServer, "__init__", no_socket)
    monkeypatch.setattr(ThreadingHTTPServer, "server_close", lambda server: None)
    server = build_server(runtime=runtime, intent_executor=IntentExecutor(intents))

    def request(path, payload=None, *, token="control", method="POST"):
        raw_body = json.dumps(payload or {}).encode()
        raw_request = (
            f"{method} {path} HTTP/1.0\r\n"
            f"X-AIASK-Agent-Control-Token: {token}\r\n"
            f"Content-Length: {len(raw_body)}\r\n\r\n"
        ).encode() + raw_body
        cls = server.RequestHandlerClass
        handler = cls.__new__(cls)
        handler.server = server
        handler.client_address = ("127.0.0.1", 1234)
        handler.rfile, handler.wfile = io.BytesIO(raw_request), io.BytesIO()
        handler.handle_one_request()
        head, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(head.split()[1]), json.loads(body)

    try:
        yield request, runtime, intents
    finally:
        server.server_close()


@pytest.mark.parametrize(
    "path",
    [
        "/v1/jobs",
        "/v1/jobs/test/run",
        "/intents",
        "/intents/test/confirm",
        "/intents/test/deny",
        "/v1/sessions/test/archive",
        "/v1/sessions/test/undo",
        "/v1/plugins/test/tools/offline/test",
        "/v1/mcp/prompts/get",
        "/v1/mcp/resources/read",
        "/v1/hermes/admin/tools/agent_test",
    ],
)
def test_fallback_rejects_wrong_control_token_before_effects(legacy, path):
    request, runtime, intents = legacy
    status, result = request(path, token="wrong")
    assert status == 401
    assert result["error"]["message"] == "invalid control token"
    assert intents.list() == []
    assert runtime.job_store.list() == []


def test_fallback_passes_through_audited_read_only_tools_and_rejects_non_reads(legacy):
    request, runtime, _ = legacy
    session_id = runtime.session_store.create_session(session_id="offline", user_id="local")
    registry = runtime.tool_registry
    registry.register(
        "agent_change",
        description="fixture",
        metadata={"category": "financial_stateful", "side_effect": "stateful"},
        handler=lambda args: pytest.fail("stateful handler called without approval"),
    )
    registry.register(
        "agent_quote",
        description="fixture",
        metadata={"category": "financial_read", "side_effect": "read_only"},
        handler=lambda args: {"code": args["code"]},
    )
    assert request("/v1/tools/agent_change", {"session_id": session_id})[0] == 403
    status, response = request("/v1/tools/agent_quote", {"session_id": session_id, "code": "X"})
    assert (status, response["data"]) == (200, {"code": "X"})
    rows = runtime.session_store.list_tool_invocations(session_id=session_id)
    assert len(rows) == 1
    assert rows[0]["source_chain"] == ["aiask_agent.server", "desktop.read_only_tool"]


def test_fallback_preserves_plugin_tool_and_command_missing_statuses(legacy, monkeypatch):
    request, _, _ = legacy
    monkeypatch.setattr("aiask_agent.plugin_runtime.NativePluginManager.get", lambda self, name: None)
    tool_status, tool = request("/v1/plugins/missing/tools/check/test")
    cmd_status, command = request("/v1/plugins/missing/commands/check/test")
    assert (tool_status, tool["error"]["type"]) == (404, "not_found")
    assert (cmd_status, command["error_code"]) == (200, "PLUGIN_COMMAND_NOT_CONFIGURED")
    assert request("/v1/plugins/missing/unknown/check/test")[0] == 404


@pytest.mark.parametrize("kind, expected", [("tools", "TOOL"), ("commands", "COMMAND")])
def test_fallback_plugin_collisions_never_invoke_a_wrapper(legacy, monkeypatch, kind, expected):
    request, _, _ = legacy
    wrapped = "agent_plugin_demo_command_run" if kind == "commands" else "agent_plugin_demo_run"
    monkeypatch.setattr("aiask_agent.plugin_runtime.NativePluginManager.get", lambda self, name: {"name": "demo"})
    monkeypatch.setattr(
        "aiask_agent.plugin_runtime.NativePluginManager.tool_name_collisions",
        lambda self: [{"name": wrapped, "definitions": [{"name": "first"}, {"name": "second"}]}],
    )
    status, response = request(f"/v1/plugins/demo/{kind}/run/test")
    assert (status, response["error_code"]) == (200, f"PLUGIN_{expected}_NAME_COLLISION")
    assert response["data"]["wrapped_name"] == wrapped
    assert response["data"]["collisions"] == [{"name": "first"}, {"name": "second"}]


def test_shared_plugin_result_keeps_the_requested_name_and_hides_runner_data():
    from aiask_agent.plugin_payloads import plugin_unavailable_payload

    plugin = {"name": "demo", "tools": [{"name": "known", "secret": "hidden"}]}
    missing_tool = plugin_unavailable_payload(
        plugin, name="alias", member="unknown", kind="tool", wrapped="agent_plugin_demo_unknown"
    )
    missing_command = plugin_unavailable_payload(
        plugin, name="alias", member="unknown", kind="command", wrapped="agent_plugin_demo_command_unknown"
    )
    assert missing_tool["data"] == {
        "plugin": "demo", "tool": "unknown", "configured": False, "available_tools": ["known"]
    }
    assert missing_command["data"] == {"plugin": "alias", "command": "unknown", "configured": False}
    assert "hidden" not in str(missing_tool)


def test_fallback_mcp_reads_keep_arguments_and_redact_failed_results(legacy, monkeypatch):
    request, _, _ = legacy

    async def get_prompt(self, server, prompt, args):
        return {"server": server, "prompt": prompt, "args": args}

    async def read_resource(self, server, uri):
        raise RuntimeError(f"{server} {uri} Authorization: Bearer fixture-value")

    monkeypatch.setattr("aiask_agent.mcp_client.MCPAggregator.get_prompt", get_prompt)
    monkeypatch.setattr("aiask_agent.mcp_client.MCPAggregator.read_resource", read_resource)
    monkeypatch.setattr("aiask_agent.mcp_client.MCPAggregator.auth_readiness", lambda self, server: {})
    status, result = request("/v1/mcp/prompts/get", {"server": "local", "name": "hello", "arguments": {"n": 2}})
    assert status == 200
    assert result == {
        "object": "mcp.prompt",
        "success": True,
        "data": {"server": "local", "prompt": "hello", "args": {"n": 2}},
        "error": None,
    }
    status, result = request("/v1/mcp/resources/read", {"server": "local", "uri": "offline"})
    assert (status, result["object"], result["error_code"]) == (200, "mcp.resource", "MCP_DISCOVERY_AUTH_REQUIRED")
    assert "fixture-value" not in str(result)
    assert "local offline" in result["error"]


def test_fallback_denied_intent_is_terminal_and_does_not_create_a_job(legacy):
    request, runtime, intents = legacy
    pending = intents.create(action="job.create", params={"name": "preview", "prompt": "offline"})
    intent_path = "/intents/" + pending["intent_id"]
    status, _ = request(intent_path + "/deny", {"reason": "dismissed"})
    assert status == 200
    assert intents.get(pending["intent_id"])["status"] == "denied"
    assert request(intent_path + "/confirm")[0] == 409
    assert runtime.job_store.list() == []
