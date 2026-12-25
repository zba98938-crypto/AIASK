"""Registry binding and policy tests with no MCP transports or plugin runners."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from aiask_agent.intents import ActionIntentStore
from aiask_agent.mcp_client import MCPOAuthRequired
from aiask_agent.sessions.store import AgentSessionStore
from aiask_agent.tool_registry import build_default_tool_registry
from aiask_agent.tools.policy import ToolPolicy, ToolPolicyEngine


def _tool(name, wrapped, level="read_only"):
    return {
        "server": "local",
        "name": name,
        "wrapped_name": wrapped,
        "side_effect": level,
        "description": f"Fixture {wrapped}",
        "parameters": {"type": "object", "properties": {}},
    }


@pytest.fixture
def stores(tmp_path):
    sessions = AgentSessionStore(tmp_path / "sessions.sqlite")
    try:
        yield sessions, ActionIntentStore(tmp_path / "intents.sqlite")
    finally:
        sessions.close()


@pytest.mark.asyncio
async def test_mcp_keeps_each_binding_and_blocks_writes_before_transport(stores):
    sessions, intents = stores
    calls = []

    async def call(name, arguments):
        calls.append(name)
        return {"name": name, "symbol": arguments["symbol"]}

    tools = [
        _tool("quote", "agent_mcp_quote"),
        _tool("record", "agent_mcp_update", "stateful"),
        _tool("strategy_manager", "agent_mcp_strategy"),
        _tool("qmt_place_order", "agent_mcp_hidden"),
        _tool("news", "agent_mcp_news"),
    ]
    registry = build_default_tool_registry(
        intents, session_store=sessions, mcp_aggregator=SimpleNamespace(financial_tools=lambda: tools, call=call)
    )
    try:
        assert "agent_mcp_hidden" not in registry.names()
        for name in ("agent_mcp_news", "agent_mcp_quote"):
            response = await registry.call_tool(name, {"symbol": "X"})
            assert response["data"] == {"name": name, "symbol": "X"}
            assert response["meta"]["source_chain"] == ["aiask_agent.mcp_client"]
        blocked = await registry.call_tool("agent_mcp_update")
        assert blocked["error_code"] == "MCP_STATEFUL_ACTION_BLOCKED"
        assert blocked["data"]["tool"] == "record"
        confirmation = await registry.call_tool(
            "agent_mcp_strategy", {"action": "delete", "kwargs": '{"strategy_id": "X"}'}
        )
        assert confirmation["error_code"] == "ACTION_INTENT_REQUIRED"
        assert confirmation["data"]["action"] == "strategy_manager.delete"
        assert confirmation["data"]["params"] == {"strategy_id": "X"}
        assert calls == ["agent_mcp_news", "agent_mcp_quote"]
    finally:
        await registry.aclose()


@pytest.mark.asyncio
async def test_mcp_auth_error_and_cancellation_keep_distinct_outcomes(stores):
    sessions, intents = stores

    async def call(name, arguments):
        if arguments["mode"] == "oauth":
            raise MCPOAuthRequired({"server": "offline", "access_token": "test-only-value"})
        if arguments["mode"] == "cancel":
            raise asyncio.CancelledError
        raise RuntimeError("unavailable")

    mcp = SimpleNamespace(financial_tools=lambda: [_tool("quote", "agent_mcp_quote")], call=call)
    registry = build_default_tool_registry(intents, session_store=sessions, mcp_aggregator=mcp)
    try:
        auth = await registry.call_tool("agent_mcp_quote", {"mode": "oauth"})
        assert auth["error_code"] == "MCP_OAUTH_REQUIRED"
        assert auth["data"] == {"server": "offline", "access_token": "[redacted]"}
        failed = await registry.call_tool("agent_mcp_quote", {"mode": "fail"})
        assert failed["error_code"] == "MCP_CALL_FAILED"
        assert failed["error"] == "unavailable"
        with pytest.raises(asyncio.CancelledError):
            await registry.call_tool("agent_mcp_quote", {"mode": "cancel"})
    finally:
        await registry.aclose()


@pytest.mark.asyncio
async def test_plugin_approval_is_scoped_to_its_owner_kind_and_wrapped_name(monkeypatch, stores, tmp_path):
    sessions, intents = stores
    called = []
    common = {"description": "Fixture", "parameters": {"type": "object", "properties": {}}}

    def definitions():
        return [
            {
                **common,
                "name": "agent_plugin_first_command",
                "plugin": "first",
                "tool": "send",
                "kind": "command",
                "side_effect": {"level": "read_only", "confirmation_required": True},
            },
            {"name": "agent_plugin_second_tool", "plugin": "second", "tool": "save", **common},
            {"name": "agent_plugin_third_tool", "plugin": "third", "tool": "inspect", "side_effect": "read_only", **common},
        ]

    async def call_tool(name, arguments):
        called.append(name)
        return {"requested": name}

    manager = SimpleNamespace(tool_definitions=definitions, call_tool=call_tool)
    monkeypatch.setattr("aiask_agent.tool_registry.NativePluginManager", lambda: manager)
    registry = build_default_tool_registry(
        intents,
        session_store=sessions,
        policy_engine=ToolPolicyEngine(ToolPolicy("general_full", True, (str(tmp_path),))),
    )
    try:
        for wrapped, owner, raw, kind in [
            ("agent_plugin_first_command", "first", "send", "command"),
            ("agent_plugin_second_tool", "second", "save", "tool"),
        ]:
            response = await registry.call_tool(wrapped, {"value": 3})
            assert response["error_code"] == "ACTION_INTENT_REQUIRED"
            assert response["data"]["executed"] is False
            stored = intents.get(response["data"]["intent"]["intent_id"])
            assert stored["status"] == "awaiting_confirmation"
            assert stored["target_action"] == f"{kind}_call"
            assert stored["params"] == {
                "plugin": owner,
                "kind": kind,
                "tool": raw,
                "wrapped_name": wrapped,
                "_created_by_agent_plugin_tool": wrapped,
                "arguments": {"value": 3},
            }
        read = await registry.call_tool("agent_plugin_third_tool")
        assert read["data"] == {"requested": "agent_plugin_third_tool"}
        assert called == ["agent_plugin_third_tool"]
    finally:
        await registry.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, error, level, guard",
    [
        ("file.write", "FILE", "filesystem_write", "filesystem_guard"),
        ("browser.click", "BROWSER", "browser_state", "browser_guard"),
        ("terminal.run", "TERMINAL", "process_execution", "terminal_guard"),
        ("process.kill", "PROCESS", "process_control", "process_guard"),
        ("code.execute_python", "CODE", "code_execution", "code_execution_guard"),
        ("plugin.tool_call", "PLUGIN", "stateful", "plugin_guard"),
        ("plugin.command_call", "PLUGIN", "stateful", "plugin_guard"),
    ],
)
async def test_generic_intent_rejects_actions_owned_by_specific_tools(stores, action, error, level, guard):
    sessions, intents = stores
    registry = build_default_tool_registry(intents, session_store=sessions)
    try:
        response = await registry.call_tool("agent_action_intent_create", {"action": action})
        assert response["error_code"] == f"{error}_INTENT_DIRECT_CREATE_BLOCKED"
        assert response["meta"]["source_chain"] == ["aiask_agent.intents", f"aiask_agent.{guard}"]
        assert response["meta"]["side_effect"] == {
            "level": level,
            "target": action,
            "confirmation_required": True,
            "idempotent": False,
        }
        assert intents.list() == []
    finally:
        await registry.aclose()


@pytest.mark.asyncio
async def test_tool_execution_preserves_arguments_and_redacts_handler_errors():
    from aiask_agent.tools.execution import execute_tool

    def handler(arguments):
        arguments.pop("code")
        raise RuntimeError("Authorization: Bearer offline-test-value")

    original = {"code": "X"}
    failure = await execute_tool(handler, "agent_test", original, policy_engine=ToolPolicyEngine())
    assert original == {"code": "X"}
    assert failure["error_code"] == "TOOL_EXECUTION_ERROR"
    assert failure["error"] == "Authorization: Bearer [redacted]"
    assert failure["meta"]["source_chain"] == ["aiask_agent.tool_registry"]

    async def cancelled(arguments):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await execute_tool(cancelled, "agent_test", original, policy_engine=ToolPolicyEngine())
