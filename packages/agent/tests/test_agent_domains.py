"""Behavior at the public Agent import and application boundaries."""
from __future__ import annotations

import asyncio


def test_public_imports_share_one_runtime_client_and_store(tmp_path) -> None:
    import aiask_agent
    from aiask_agent.model_client import MockModelClient
    from aiask_agent.models.client import MockModelClient as Client
    from aiask_agent.runtime import AgentRunResult, AgentRuntime
    from aiask_agent.runtime.loop import AgentRuntime as Loop
    from aiask_agent.session_store import AgentSessionStore
    from aiask_agent.sessions.store import AgentSessionStore as Store

    assert aiask_agent.AgentRuntime is AgentRuntime is Loop
    assert aiask_agent.AgentSessionStore is AgentSessionStore is Store
    assert aiask_agent.AgentRunResult is AgentRunResult
    assert MockModelClient is Client
    store = Store(tmp_path / "state.sqlite3")
    runtime = Loop(session_store=store, model_client=MockModelClient())
    try:
        result = asyncio.run(runtime.run([{"role": "user", "content": "hello"}]))
        assert type(result) is AgentRunResult
        assert store.get_run(result.run_id)["status"] == result.status == "completed"
    finally:
        runtime.close()


def test_full_capability_builders_share_intents_and_keep_optional_clients_lazy(tmp_path, monkeypatch) -> None:
    import sys

    from aiask_agent.general_tools import build_general_tool_handlers
    from aiask_agent.intents import ActionIntentStore
    from aiask_agent.native_capabilities import build_native_capability_handlers
    from aiask_agent.sessions import AgentSessionStore
    from aiask_agent.tools.policy import GENERAL_FULL_TOOLSET, ToolPolicy

    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    policy = ToolPolicy(GENERAL_FULL_TOOLSET, True, (str(tmp_path),))
    intents = ActionIntentStore(tmp_path / "intents.sqlite3")
    store = AgentSessionStore(tmp_path / "state.sqlite3")
    tools = build_general_tool_handlers(policy, state_path=store.path, intent_store=intents)
    native = build_native_capability_handlers(policy=policy, session_store=store, intent_store=intents)
    for handlers, name, params, action, level in (
        (tools, "agent_terminal", {"command": "pwd", "cwd": str(tmp_path)}, "terminal.run", "process_execution"),
        (tools, "agent_browser_navigate", {"url": "https://example.invalid"}, "browser.navigate", "browser_state"),
        (native, "agent_learning_apply", {"proposal_id": "test"}, "learning.apply", "filesystem_write"),
        (native, "agent_ha_call_service", {"domain": "light", "service": "turn_on"}, "homeassistant.call_service", "physical_state_change"),
        (native, "agent_message_send", {"target": "self", "message": "test"}, "gateway.send_message", "external_message"),
    ):
        result = asyncio.run(handlers[name](params))
        assert result["error_code"] == "ACTION_INTENT_REQUIRED"
        assert result["data"]["executed"] is False
        assert result["meta"]["side_effect"]["level"] == level
        assert result["meta"]["side_effect"]["confirmation_required"] is True
        intent_id = result["data"]["intent"]["intent_id"]
        assert intents.get(intent_id)["action"] == action
    snapshot = asyncio.run(tools["agent_browser_snapshot"]({}))
    assert snapshot["success"] is False
    assert "optional dependency: playwright" in snapshot["error"]
    assert asyncio.run(native["agent_vision_analyze"]({}))["error"] == "image_path or image_url is required"
    store.close()


def test_message_outbox_distinguishes_local_queue_and_failed_delivery(tmp_path, monkeypatch) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace

    from aiask_agent.capabilities import message_outbox
    from aiask_agent.native_capabilities import MessageOutbox

    monkeypatch.delenv("AIASK_AGENT_MESSAGE_WEBHOOK_URL", raising=False)
    outbox = MessageOutbox(tmp_path / "outbox.sqlite3")
    queued = outbox.send(platform="local", target="local", message="test")
    assert queued["status"] == "queued"
    assert queued["result"] == {"delivered": False, "transport": "outbox"}

    monkeypatch.setenv("AIASK_AGENT_MESSAGE_WEBHOOK_URL", "https://example.invalid/")
    monkeypatch.setattr(message_outbox, "urlopen", lambda *a, **kw: nullcontext(SimpleNamespace(status=503)))
    failed = outbox.send(platform="local", target="local", message="test")
    assert failed["status"] == "failed"
    assert failed["result"] == {"delivered": False, "transport": "webhook", "status": 503}


def test_app_closes_full_and_default_shared_resources_once(tmp_path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from aiask_agent import AgentRuntime, AgentSessionStore
    from aiask_agent.models.client import MockModelClient
    from aiask_agent.server import create_app

    closed = []
    store = AgentSessionStore(tmp_path / "state.sqlite3")
    client = MockModelClient()
    close = store.close

    def close_store():
        closed.append("store")
        close()

    async def close_client():
        closed.append("client")

    monkeypatch.setattr(store, "close", close_store)
    monkeypatch.setattr(client, "aclose", close_client, raising=False)
    monkeypatch.setenv("AIASK_AGENT_ENABLE_HERMES_FULL", "1")
    runtime = AgentRuntime(session_store=store, model_client=client)
    with TestClient(create_app(runtime=runtime)) as http:
        detail = http.get("/health/detailed").json()
        assert detail["hermes"]["full_mode_active"] is True
        assert closed == []
    runtime.close()
    assert closed == ["client", "store"]


def test_full_runtime_reset_drops_only_its_scheduler(tmp_path, monkeypatch) -> None:
    from aiask_agent import AgentRuntime, AgentSessionStore
    from aiask_agent.models.client import MockModelClient
    from aiask_agent.runtime.factories import FullRuntimeManager

    store = AgentSessionStore(tmp_path / "state.sqlite3")
    runtime = AgentRuntime(session_store=store, model_client=MockModelClient())
    manager = FullRuntimeManager(runtime)
    full = manager.build()
    stopped = []
    monkeypatch.setattr(full.scheduler, "stop", lambda: stopped.append("full"))

    async def exercise_reset():
        manager.reset()
        manager.reset()
        assert stopped == ["full"]
        assert manager.current() is None
        assert manager.build() is not full
        await manager.aclose()
        assert manager.current() is None
        assert store.get_session(store.create_session()) is not None

    try:
        asyncio.run(exercise_reset())
    finally:
        runtime.close()


def test_gateway_shutdown_failure_still_releases_shared_model(tmp_path, monkeypatch) -> None:
    import pytest
    from fastapi.testclient import TestClient

    from aiask_agent import AgentRuntime, AgentSessionStore, gateway_daemon
    from aiask_agent.models.client import MockModelClient
    from aiask_agent.server import create_app

    events = []

    class FakeDaemon:
        def __init__(self, **kwargs):
            pass

        async def start(self):
            events.append("start")

        def status(self):
            return {
                "running": True,
                "state": "running",
                "listeners": {"telegram": {"state": "running", "message_count": 5}},
            }

        async def stop(self):
            events.append("stop")
            raise RuntimeError("failed shutdown")

    monkeypatch.setattr(gateway_daemon, "GatewayDaemon", FakeDaemon)
    monkeypatch.setenv("AIASK_GATEWAY_DAEMON_ENABLED", "1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "local-placeholder")
    monkeypatch.setenv("AIASK_AGENT_ENABLE_HERMES_FULL", "1")
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "test-token")
    client = MockModelClient()
    monkeypatch.setattr(client, "close", lambda: events.append("close"), raising=False)
    runtime = AgentRuntime(session_store=AgentSessionStore(tmp_path / "state.sqlite3"), model_client=client)
    with pytest.raises(RuntimeError, match="failed shutdown"):
        with TestClient(create_app(runtime=runtime)) as http:
            status = http.get("/v1/gateway/daemon/status", headers={"X-AIASK-Agent-Control-Token": "test-token"})
            assert status.json()["data"]["running"] is True
            connectors = http.get("/v1/connectors?type=platform", headers={"X-AIASK-Agent-Control-Token": "test-token"})
            telegram = next(row for row in connectors.json()["data"] if row["name"] == "telegram")
            assert telegram["connected"] is True
            assert telegram["metadata"]["message_count"] == 5
    assert events == ["start", "stop", "close"]


def test_server_gateway_command_uses_explicit_dependencies(capsys, monkeypatch) -> None:
    import json

    from aiask_agent.gateway import GatewayRuntime
    from aiask_agent.server import main

    monkeypatch.setattr(GatewayRuntime, "status", lambda self: {"running": False})
    main(["gateway", "status"])
    assert json.loads(capsys.readouterr().out) == {"running": False}


def test_server_entry_points_and_isolated_session_router(tmp_path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from aiask_agent import AgentRuntime, AgentSessionStore
    from aiask_agent.app.composition import create_app
    from aiask_agent.app.sessions import SessionRun
    from aiask_agent.fallback_server import build_server
    from aiask_agent.intents import ActionIntentStore
    from aiask_agent.models.client import MockModelClient
    from aiask_agent.request_context import request_user_id_from_payload
    from aiask_agent.route_auth import Auth
    from aiask_agent.routes.run_history import create_run_history_router
    from aiask_agent import server

    assert server.create_app is create_app
    assert server.build_server is build_server
    runtime = AgentRuntime(session_store=AgentSessionStore(tmp_path / "state.sqlite3"), model_client=MockModelClient())
    auth = Auth(
        runtime=runtime,
        build_full_runtime=lambda: None,
        request_user_id_from_payload=request_user_id_from_payload,
    )
    sessions = SessionRun(runtime=runtime, intent_store=ActionIntentStore(tmp_path / "intents.sqlite3"))
    app = FastAPI()
    app.include_router(create_run_history_router(auth=auth, sessions=sessions))
    try:
        result = asyncio.run(runtime.run([{"role": "user", "content": "hello"}]))
        with TestClient(app) as http:
            response = http.get("/v1/runs")
            assert response.status_code == 200
            assert response.json()["data"][0]["run_id"] == result.run_id
            assert http.get("/v1/ai/status").status_code == 404
    finally:
        runtime.close()


def test_cancellation_during_model_call_matches_run_and_response(tmp_path) -> None:
    from aiask_agent import AgentRuntime, AgentSessionStore
    from aiask_agent.models.client import ModelResponse

    store = AgentSessionStore(tmp_path / "state.sqlite3")

    class CancelDuringCompletion:
        async def complete(self, **kwargs):
            run = store.list_runs(limit=1)[0]
            store.update_run(run["run_id"], status="cancelled", payload=run["payload"])
            return ModelResponse(content="late reply")

    runtime = AgentRuntime(session_store=store, model_client=CancelDuringCompletion())
    try:
        result = asyncio.run(runtime.run([{"role": "user", "content": "hello"}]))
        assert result.status == "cancelled"
        assert not any(item["event"] in {"run.completed", "model.delta"} for item in result.audit_events)
        assert "late reply" not in [message.get("content") for message in store.get_messages(result.session_id)]
        assert store.get_response(result.response_id)["status"] == result.status
        assert store.get_run(result.run_id)["status"] == result.status
        assert store.get_run(result.run_id)["payload"]["status"] == result.status
    finally:
        runtime.close()


def test_response_and_chat_streams_are_served_from_the_same_runtime(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from aiask_agent import AgentRuntime, AgentSessionStore
    from aiask_agent.models.client import MockModelClient
    from aiask_agent.server import create_app

    store = AgentSessionStore(tmp_path / "state.sqlite3")
    runtime = AgentRuntime(session_store=store, model_client=MockModelClient())
    with TestClient(create_app(runtime=runtime)) as http:
        response = http.post("/v1/responses", json={"input": "hello", "stream": True})
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "event: response.completed" in response.text
        assert response.text.endswith("data: [DONE]\n\n")
        chat = http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hello"}], "stream": True})
        assert chat.headers["content-type"].startswith("text/event-stream")
        assert "chat.completion.chunk" in chat.text
        assert chat.text.endswith("data: [DONE]\n\n")
        assert len(store.list_runs(status="completed")) == 2
