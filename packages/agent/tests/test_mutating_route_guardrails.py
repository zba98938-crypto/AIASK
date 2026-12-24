from __future__ import annotations

import re
from pathlib import Path

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from aiask_agent.intents import ActionIntentStore, IntentExecutor
from aiask_agent.model_client import MockModelClient
from aiask_agent.runtime import AgentRuntime
from aiask_agent.server import create_app
from aiask_agent.session_store import AgentSessionStore


MUTATING_METHODS = {"DELETE", "PATCH", "POST"}

MUTATING_ROUTE_GUARDRAILS: dict[tuple[str, str], str] = {
    ("DELETE", "/v1/jobs/{job_id}"): "control_token_required",
    ("DELETE", "/v1/mcp/servers/{name}"): "full_mode_action_intent",
    ("DELETE", "/v1/responses/{response_id}"): "control_token_required",
    ("DELETE", "/v1/skills/{name}"): "full_mode_action_intent",
    ("DELETE", "/v1/webhooks/{webhook_id}"): "full_mode_action_intent",
    ("PATCH", "/v1/ai/config"): "control_token_required",
    ("PATCH", "/v1/users/local-profile"): "control_token_required",
    ("PATCH", "/v1/users/{user_id}/data-policy"): "control_token_required",
    ("PATCH", "/v1/jobs/{job_id}"): "control_token_required",
    ("PATCH", "/v1/mcp/servers/{name}"): "full_mode_action_intent",
    ("PATCH", "/v1/plugins/{name}"): "full_mode_action_intent",
    ("PATCH", "/v1/rl/config"): "full_mode_action_intent",
    ("PATCH", "/v1/skills/{name}"): "full_mode_action_intent",
    ("POST", "/intents"): "control_token_required",
    ("POST", "/intents/{intent_id}/confirm"): "control_token_required",
    ("POST", "/intents/{intent_id}/deny"): "control_token_required",
    ("POST", "/v1/ai/smoke"): "api_diagnostic",
    ("POST", "/v1/approvals/{approval_id}/{decision}"): "control_token_required",
    ("POST", "/v1/chat/completions"): "api_conversation_write",
    ("POST", "/v1/connectors/{connector_type}/{name}/test"): "full_mode_required",
    ("POST", "/v1/finance/broker/analytics/run"): "control_token_required",
    ("POST", "/v1/finance/broker/sync"): "control_token_required",
    ("POST", "/v1/data/sync-plan"): "api_preview_plan",
    ("POST", "/v1/users/events"): "api_audit_or_feedback",
    ("POST", "/v1/users/feedback"): "api_audit_or_feedback",
    ("POST", "/v1/finance/manager/intent"): "control_token_required",
    ("POST", "/v1/finance/manager/query"): "api_finance_read_only_query",
    ("POST", "/v1/finance/quant/research-runs"): "api_finance_audited_run",
    ("POST", "/v1/users/retention/sweep"): "control_token_required",
    ("POST", "/v1/data/stock-data-sources"): "control_token_required",
    ("POST", "/v1/data/stock-data-sources/test"): "control_token_required",
    ("POST", "/v1/users/local-profile"): "control_token_required",
    ("POST", "/v1/users/{user_id}/delete"): "control_token_required",
    ("POST", "/v1/gateway/direct-deliver"): "full_mode_action_intent",
    ("POST", "/v1/gateway/directory/refresh"): "full_mode_action_intent",
    ("POST", "/v1/gateway/messages/{message_id}/retry"): "full_mode_action_intent",
    ("POST", "/v1/gateway/pairing"): "full_mode_action_intent",
    ("POST", "/v1/gateway/platforms/{platform}/start"): "full_mode_action_intent",
    ("POST", "/v1/gateway/platforms/{platform}/stop"): "full_mode_action_intent",
    ("POST", "/v1/gateway/send"): "full_mode_action_intent",
    ("POST", "/v1/gateway/webhooks/{platform}"): "external_inbound_webhook",
    ("POST", "/v1/hermes/admin/tools/{tool_name}"): "full_mode_tool_policy_delegate",
    ("POST", "/v1/hermes/sessions"): "control_token_required",
    ("POST", "/v1/jobs"): "control_token_required",
    ("POST", "/v1/jobs/{job_id}/run"): "control_token_required",
    ("POST", "/v1/learning/apply"): "full_mode_action_intent",
    ("POST", "/v1/mcp/discover"): "full_mode_action_intent",
    ("POST", "/v1/mcp/oauth/callback"): "full_mode_action_intent",
    ("POST", "/v1/mcp/oauth/start"): "full_mode_required",
    ("POST", "/v1/mcp/prompts/get"): "full_mode_required",
    ("POST", "/v1/mcp/register-local"): "full_mode_action_intent",
    ("POST", "/v1/mcp/resources/read"): "full_mode_required",
    ("POST", "/v1/mcp/servers"): "full_mode_action_intent",
    ("POST", "/v1/plugins"): "full_mode_action_intent",
    ("POST", "/v1/plugins/{name}/commands/{command}/test"): "full_mode_plugin_test_delegate",
    ("POST", "/v1/plugins/{name}/tools/{tool}/test"): "full_mode_plugin_test_delegate",
    ("POST", "/v1/responses"): "api_conversation_write",
    ("POST", "/v1/rl/runs"): "full_mode_action_intent",
    ("POST", "/v1/rl/runs/{run_id}/stop"): "full_mode_action_intent",
    ("POST", "/v1/runs/{run_id}/cancel"): "control_token_required",
    ("POST", "/v1/runs/{run_id}/steer"): "control_token_required",
    ("POST", "/v1/runs/{run_id}/stop"): "control_token_required_delegate",
    ("POST", "/v1/sessions/batch/archive"): "control_token_required",
    ("POST", "/v1/sessions/{session_id}/archive"): "control_token_required",
    ("POST", "/v1/sessions/{session_id}/undo"): "control_token_required",
    ("POST", "/v1/skills"): "full_mode_action_intent",
    ("POST", "/v1/tools/{tool_name}"): "api_read_only_tool_allowlist",
    # The removed /v1/desktop/* facade. These verbs reach one catch-all that
    # always answers 404 and never touches state, so no guard is required --
    # but they must still be classified so a real route cannot hide here.
    ("DELETE", "/v1/desktop/{removed_path:path}"): "removed_route_404",
    ("PATCH", "/v1/desktop/{removed_path:path}"): "removed_route_404",
    ("POST", "/v1/desktop/{removed_path:path}"): "removed_route_404",
    ("POST", "/v1/webhooks"): "full_mode_action_intent",
    ("POST", "/v1/webhooks/{webhook_id}/trigger"): "full_mode_action_intent",
}

LOW_PRIVILEGE_API_CLASSES = {
    "api_audit_or_feedback",
    "api_conversation_write",
    "api_diagnostic",
    "api_finance_audited_run",
    "api_finance_read_only_query",
    "api_preview_plan",
    "api_read_only_tool_allowlist",
}

DANGEROUS_PATH_TOKENS = (
    "/approvals",
    "/archive",
    "/broker/analytics/run",
    "/broker/sync",
    "/cancel",
    "/data-policy",
    "/delete",
    "/direct-deliver",
    "/files",
    "/financial-manager/intent",
    "/gateway/directory",
    "/gateway/messages",
    "/gateway/pairing",
    "/gateway/platforms",
    "/intents",
    "/jobs",
    "/learning",
    "/local-profile",
    "/mcp",
    "/plugins",
    "/retention",
    "/rl",
    "/send",
    "/skills",
    "/steer",
    "/stock-data-sources",
    "/stock-pools",
    "/strategies",
    "/undo",
    "/webhooks",
)


FULL_MODE_CLASSES = {
    "full_mode_action_intent",
    "full_mode_plugin_test_delegate",
    "full_mode_tool_policy_delegate",
    "full_mode_required",
}
CONTROL_CLASSES = {"control_token_required", "control_token_required_delegate"}


def _application(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIASK_AGENT_LOAD_PROJECT_ENV", "0")
    monkeypatch.delenv("AIASK_AGENT_MCP_CONFIG", raising=False)
    monkeypatch.delenv("MCP_PORT", raising=False)
    runtime = AgentRuntime(
        model_client=MockModelClient(),
        session_store=AgentSessionStore(tmp_path / "state.sqlite3"),
        max_iterations=1,
    )
    intents = ActionIntentStore(tmp_path / "intents.sqlite3")
    return create_app(runtime=runtime, intent_executor=IntentExecutor(intents)), intents


def _request_path(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "local", path)


def _format_routes(routes: set[tuple[str, str]]) -> str:
    return "\n".join(f"{method} {path}" for method, path in sorted(routes))


def test_every_mutating_route_has_guardrail_classification(tmp_path, monkeypatch) -> None:
    app, _ = _application(tmp_path, monkeypatch)
    with TestClient(app):
        current_routes = {
            (method, route.path)
            for route in app.routes if isinstance(route, APIRoute)
            for method in (route.methods or set()) & MUTATING_METHODS
        }
    classified_routes = set(MUTATING_ROUTE_GUARDRAILS)
    missing = current_routes - classified_routes
    stale = classified_routes - current_routes
    allowed = LOW_PRIVILEGE_API_CLASSES | FULL_MODE_CLASSES | CONTROL_CLASSES | {
        "external_inbound_webhook", "removed_route_404",
    }
    invalid_categories = set(MUTATING_ROUTE_GUARDRAILS.values()) - allowed

    assert not missing, f"unclassified mutating routes:\n{_format_routes(missing)}"
    assert not stale, f"stale mutating route classifications:\n{_format_routes(stale)}"
    assert not invalid_categories, f"unknown guardrail categories: {sorted(invalid_categories)}"


def test_mutating_route_classifications_match_handler_guardrails(tmp_path, monkeypatch) -> None:
    """Exercise each route, including delegate paths, without enabling any live integrations."""
    app, intents = _application(tmp_path, monkeypatch)
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "test-control")
    monkeypatch.setenv("AIASK_AGENT_API_TOKEN", "test-api")
    with TestClient(app, client=("192.0.2.1", 12345)) as remote:
        for (method, path), category in sorted(MUTATING_ROUTE_GUARDRAILS.items()):
            response = remote.request(method, _request_path(path), json={})
            if category == "removed_route_404":
                assert response.status_code == 404, (method, path)
                assert response.json()["error_code"] == "ROUTE_REMOVED"
            elif category in FULL_MODE_CLASSES:
                assert response.status_code == 503, (method, path)
            else:
                assert response.status_code == 401, (method, path)
    assert intents.list() == []

    app, intents = _application(tmp_path, monkeypatch)
    with TestClient(app) as local:
        for (method, path), category in sorted(MUTATING_ROUTE_GUARDRAILS.items()):
            if category in CONTROL_CLASSES:
                response = local.request(method, _request_path(path), json={})
                assert response.status_code == 401, (method, path)
        monkeypatch.setenv("AIASK_AGENT_ENABLE_HERMES_FULL", "1")
        for (method, path), category in sorted(MUTATING_ROUTE_GUARDRAILS.items()):
            if category in FULL_MODE_CLASSES:
                response = local.request(method, _request_path(path), json={})
                assert response.status_code == 401, (method, path)
        assert intents.list() == []

        local.headers["X-AIASK-Agent-Control-Token"] = "test-control"
        for (method, path), category in sorted(MUTATING_ROUTE_GUARDRAILS.items()):
            if category != "full_mode_action_intent":
                continue
            response = local.request(method, _request_path(path), json={"name": "example", "server": "example"})
            assert response.status_code == 200, (method, path, response.text)
            result = response.json()
            assert result["meta"]["action_intent_required"] is True, (method, path)
            intent_id = result["data"]["intent"]["intent_id"]
            assert intents.get(intent_id)["status"] == "awaiting_confirmation", (method, path)


def test_admin_full_tool_route_preserves_tool_action_intent_guards(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AIASK_AGENT_ENABLE_GENERAL_TOOLS", "1")
    monkeypatch.setenv("AIASK_AGENT_TOOLSET", "general_full")
    app, intents = _application(tmp_path, monkeypatch)
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "test-control")
    monkeypatch.setenv("AIASK_AGENT_ENABLE_HERMES_FULL", "1")
    with TestClient(app, headers={"X-AIASK-Agent-Control-Token": "test-control"}) as http:
        payload = {"proposal_id": "nonexistent"}
        public = http.post("/v1/tools/agent_learning_apply", json=payload)
        assert public.status_code == 403
        assert intents.list() == []
        response = http.post("/v1/hermes/admin/tools/agent_learning_apply", json=payload)
        assert response.status_code == 200
        body = response.json()
        assert body["error_code"] == "ACTION_INTENT_REQUIRED"
        assert body["data"]["executed"] is False
        assert intents.get(body["data"]["intent"]["intent_id"])["status"] == "awaiting_confirmation"


def test_dangerous_mutating_routes_cannot_be_classified_as_plain_api() -> None:
    violations = []
    for (method, path), category in sorted(MUTATING_ROUTE_GUARDRAILS.items()):
        if category not in LOW_PRIVILEGE_API_CLASSES:
            continue
        lower_path = path.lower()
        token = next((item for item in DANGEROUS_PATH_TOKENS if item in lower_path), None)
        if token:
            violations.append(f"{method} {path} -> {category} matched {token}")

    assert not violations, "dangerous route tokens require control/full/explicit inbound classification:\n" + "\n".join(violations)
