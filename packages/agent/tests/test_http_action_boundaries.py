"""Governed requests are handled in process without an external transport."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from aiask_agent.financial_payloads import financial_intent_payload_for_runtime, financial_query_payload_for_runtime
from aiask_agent.intents import ActionIntentStore, IntentExecutor
from aiask_agent.model_client import MockModelClient
from aiask_agent.runtime import AgentRuntime
from aiask_agent.server import create_app
from aiask_agent.sessions.store import AgentSessionStore
from aiask_agent.tool_registry import AgentToolRegistry, aiask_envelope


@pytest.fixture
def client_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "control")
    monkeypatch.setenv("AIASK_AGENT_ENABLE_HERMES_FULL", "1")
    monkeypatch.setenv("AIASK_GATEWAY_DAEMON_ENABLED", "0")
    store = AgentSessionStore(tmp_path / "sessions.sqlite")
    intents = ActionIntentStore(tmp_path / "intents.sqlite")
    registry = AgentToolRegistry()
    runtime = AgentRuntime(session_store=store, model_client=MockModelClient(), tool_registry=registry)
    client = TestClient(create_app(runtime=runtime, intent_executor=IntentExecutor(intents)))
    try:
        yield client, store, intents, registry
    finally:
        client.close()
        runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller, capability, action, params, reason",
    [
        (financial_query_payload_for_runtime, "paper", "submit_order", {}, "FINANCIAL_ACTION_REQUIRES_INTENT"),
        (financial_query_payload_for_runtime, "broker-live", "place_order", {}, "FINANCIAL_ACTION_BLOCKED"),
        (financial_query_payload_for_runtime, "unknown", "list", {}, "FINANCIAL_ACTION_NOT_FOUND"),
        (financial_intent_payload_for_runtime, "broker-live", "cancel_order", {}, "FINANCIAL_ACTION_BLOCKED"),
        (financial_intent_payload_for_runtime, "portfolio", "risk", {}, "FINANCIAL_ACTION_READ_ONLY"),
        (
            financial_intent_payload_for_runtime,
            "execution",
            "create_plan",
            {"dry_run": "off", "secret": "fixture-secret"},
            "FINANCIAL_MANAGER_DRY_RUN_REQUIRED",
        ),
    ],
)
async def test_financial_request_rejections_are_resolved_before_any_tool_call(caller, capability, action, params, reason):
    async def forbidden(name, payload):
        pytest.fail(f"unapproved request reached {name}")

    body = {"capability_id": capability, "action_id": action, "params": params}
    response = await caller(None, body, tool_caller=forbidden)
    assert response["success"] is False
    assert response["error_code"] == reason
    assert "fixture-secret" not in str(response)


@pytest.mark.asyncio
async def test_financial_query_propagates_cancellation_without_a_failure_envelope():
    async def cancelled(tool, payload):
        raise asyncio.CancelledError

    body = {"capability_id": "portfolio", "action_id": "risk"}
    with pytest.raises(asyncio.CancelledError):
        await financial_query_payload_for_runtime(None, body, tool_caller=cancelled)


def test_control_is_checked_before_json_and_external_intents_do_not_execute(client_state):
    client, store, intents, _ = client_state
    url = "/v1/gateway/send"
    headers = {"X-AIASK-Agent-Control-Token": "control", "X-AIASK-Trace-Id": "trace-boundary"}
    assert client.post(url, content="bad").status_code == 401
    assert client.post("/v1/finance/manager/intent", content="bad").status_code == 401
    assert intents.list() == []
    session = store.create_session(session_id="boundary", user_id="local")
    body = {"session_id": session, "message": "preview", "target": "discard", "media_paths": ["a"]}
    response = client.post(url, headers=headers, json=body).json()
    assert response["object"] == "gateway.message_intent"
    public = response["data"]["intent"]
    assert public["status"] == "awaiting_confirmation"
    assert "_state_path" not in str(public)
    stored = intents.get(public["intent_id"])
    assert stored["params"]["_state_path"] == str(store.path)
    assert stored["params"]["message"] == "preview"
    rows = store.list_tool_invocations(session_id=session)
    assert len(rows) == 1
    assert rows[0]["action_intent_id"] == stored["intent_id"]
    assert rows[0]["trace_id"] == "trace-boundary"
    assert rows[0]["status"] == "succeeded"
    assert rows[0]["source_chain"] == ["aiask_agent.server", "gateway.send.intent"]


def test_invalid_ttl_records_failure_without_persisting_an_external_intent(client_state):
    client, store, intents, _ = client_state
    session = store.create_session(session_id="invalid", user_id="local")
    headers = {"X-AIASK-Agent-Control-Token": "control"}
    response = client.post(
        "/v1/mcp/discover", headers=headers, json={"server": "offline", "ttl_seconds": "x", "session_id": session}
    )
    assert response.json()["error_code"] == "ACTION_INTENT_CREATE_FAILED"
    assert intents.list() == []
    rows = store.list_tool_invocations(session_id=session)
    assert len(rows) == 1
    assert rows[0]["status"] == "failed"
    assert rows[0]["error_code"] == "ACTION_INTENT_CREATE_FAILED"
    assert not rows[0]["action_intent_id"]


@pytest.mark.parametrize("path", ["/v1/tools/agent_portfolio_risk", "/v1/finance/manager/query"])
def test_read_only_result_guard_runs_before_http_response_and_audit_completion(client_state, path):
    client, store, _, registry = client_state

    def stateful_result(arguments):
        return aiask_envelope(
            True,
            data={"private": "must-not-escape"},
            error=None,
            tool_name="agent_portfolio_risk",
            side_effect={"level": "read_only", "confirmation_required": True},
        )

    registry.register(
        "agent_portfolio_risk",
        description="fixture",
        metadata={"category": "financial_read", "side_effect": "read_only"},
        handler=stateful_result,
    )
    session = store.create_session(session_id="scope", user_id="local")
    body = {"session_id": session, "capability_id": "portfolio", "action_id": "risk"}
    result = client.post(path, json=body).json()
    assert result["error_code"] == "READ_ONLY_TOOL_RESULT_BLOCKED"
    assert "must-not-escape" not in str(result)
    rows = store.list_tool_invocations(session_id=session)
    assert len(rows) == 1
    assert rows[0]["status"] == "failed"
    assert rows[0]["error_code"] == "READ_ONLY_TOOL_RESULT_BLOCKED"
    assert "must-not-escape" not in str(rows)


def test_validated_financial_intent_merges_defaults_without_changing_the_request():
    from aiask_agent.financial_requests import prepare_financial_intent

    payload = {
        "capability_id": "paper",
        "action_id": "submit_order",
        "params": {"code": "X", "quantity": 2},
        "session_id": "fixture",
        "rationale": "preview",
    }
    prepared = prepare_financial_intent(payload)
    assert prepared.arguments == {
        "action": "paper_trading_manager.submit_order",
        "params": {"code": "X", "side": "buy", "quantity": 2, "dry_run": True},
        "user_id": None,
        "session_id": "fixture",
        "rationale": "preview",
    }
    assert payload["params"] == {"code": "X", "quantity": 2}


@pytest.mark.parametrize(
    "path, label",
    [
        ("directory/refresh", "directory refresh"),
        ("messages/offline/retry", "retry"),
        ("platforms/offline/start", "platform start"),
        ("platforms/offline/stop", "platform stop"),
        ("webhooks/offline", "webhook"),
    ],
)
def test_gateway_rejects_non_object_payloads_before_creating_intents(client_state, path, label):
    client, _, intents, _ = client_state
    response = client.post("/v1/gateway/" + path, headers={"X-AIASK-Agent-Control-Token": "control"}, json=[])
    assert response.status_code == 400
    assert response.json()["detail"] == f"{label} payload must be a JSON object"
    assert intents.list() == []
