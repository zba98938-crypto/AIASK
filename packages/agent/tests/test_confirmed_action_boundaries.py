"""Only in-memory tool registrations and borrowed runtimes are used here."""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import pytest

from aiask_agent.adapters import akshare
from aiask_agent.adapters.confirmed_actions import execute_confirmed_action
from aiask_agent.control_context import control_context_reason


def _register_manager(monkeypatch, manager, register):
    module = SimpleNamespace(**{f"register_{manager}": register})
    monkeypatch.setitem(sys.modules, f"akshare_mcp.tools.managers.{manager}", module)


@pytest.mark.asyncio
async def test_akshare_binding_selects_by_name_and_filters_only_closed_signatures(monkeypatch):
    def register(mcp):
        @mcp.tool
        def quote(code):
            return {"code": code}

        @mcp.tool(description="test")
        async def history(code, **options):
            return {"code": code, **options}

    monkeypatch.setattr(akshare, "import_module", lambda name: SimpleNamespace(register=register))
    history = akshare.load_registered_tool("test_market", "history")
    quote = akshare.load_registered_tool("test_market", "quote")
    args = {"code": "X", "period": 5}
    assert await akshare.call_function(quote, args) == {"code": "X"}
    assert await akshare.call_function(history, args) == {"code": "X", "period": 5}
    with pytest.raises(RuntimeError, match="test_market did not register missing"):
        akshare.load_registered_tool("test_market", "missing")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, params, error_code",
    [
        ("portfolio_manager.create", {"name": " "}, "FINANCIAL_MANAGER_INVALID_PARAMS"),
        ("portfolio_manager.add_holding", {"portfolio_id": 1, "code": "X"}, "FINANCIAL_MANAGER_INVALID_PARAMS"),
        ("execution_manager.create_plan", {"algorithm": "live"}, "FINANCIAL_MANAGER_INVALID_PARAMS"),
        ("execution_manager.create_plan", {"dry_run": "off"}, "FINANCIAL_MANAGER_DRY_RUN_REQUIRED"),
        ("paper_trading_manager.submit_order", {"dry_run": 0}, "FINANCIAL_MANAGER_DRY_RUN_REQUIRED"),
        ("live_trading_manager.place_order", {}, "CONFIRMED_ACTION_SCOPE_BLOCKED"),
    ],
)
async def test_rejected_financial_actions_do_not_resolve_managers(monkeypatch, action, params, error_code):
    def forbidden(_):
        pytest.fail("rejected actions cannot reach a manager")

    _register_manager(monkeypatch, action.split(".")[0], forbidden)
    result = await execute_confirmed_action("financial_manager", action, params)
    assert result["success"] is False
    assert result["error_code"] == error_code
    assert result["secrets_redacted"] is True


@pytest.mark.asyncio
async def test_confirmed_execution_plan_forwards_dry_run_twice_and_normalizes_aliases(monkeypatch):
    def register(mcp):
        @mcp.tool()
        async def execution_manager(*, action, params, dry_run):
            return {"success": True, "data": [action, params, dry_run], "error": None}

    _register_manager(monkeypatch, "execution_manager", register)
    args = {"code": "X", "quantity": 2, "algorithm": " VWAP ", "duration": 5}
    response = await execute_confirmed_action("financial_manager", "execution_manager.create_plan", args)
    assert response["data"] == [
        "vwap",
        {
            "code": "X",
            "quantity": 2,
            "algorithm": "vwap",
            "duration": 5,
            "duration_minutes": 5,
            "total_quantity": 2,
            "total_shares": 2,
            "dry_run": True,
        },
        True,
    ]
    assert "dry_run" not in args


@pytest.mark.asyncio
async def test_confirmed_paper_order_is_preview_only(monkeypatch):
    _register_manager(monkeypatch, "paper_trading_manager", lambda _: pytest.fail("paper order was sent"))
    response = await execute_confirmed_action(
        "financial_manager", "paper_trading_manager.submit_order", {"code": "X", "shares": 7}
    )
    assert response["success"] is True
    assert response["data"]["status"] == "dry_run_preview"
    assert response["data"]["dry_run"] is True
    assert response["data"]["quantity"] == 7


@pytest.mark.asyncio
async def test_data_sync_preserves_maintenance_alias_and_missing_registration_failure(monkeypatch):
    def register(mcp):
        @mcp.tool
        def data_sync_manager(*, action, params, task_type, **options):
            return [action, task_type, options["codes"], params["force"]]

    _register_manager(monkeypatch, "data_sync_manager", register)
    response = await execute_confirmed_action("data_sync", "maintenance", {"type": "research", "codes": ["X"], "force": False})
    assert response["data"] == ["run_due_schedules", "research", ["X"], False]
    _register_manager(monkeypatch, "data_sync_manager", lambda _: None)
    failure = await execute_confirmed_action("data_sync", "sync")
    assert failure["error_code"] == "DATA_SYNC_EXECUTION_FAILED"
    assert failure["data"]["dependency"] == "data_sync"
    assert failure["data"]["action"] == "sync"
    assert failure["error"] == "data_sync_manager was not registered"


@pytest.mark.asyncio
async def test_manager_error_is_redacted_and_cancellation_escapes(monkeypatch):
    def register(mcp):
        @mcp.tool()
        async def watchlist_manager(*, action, params):
            if action == "remove":
                raise asyncio.CancelledError
            raise RuntimeError("Authorization: Bearer fake-test-credential")

    _register_manager(monkeypatch, "watchlist_manager", register)
    failure = await execute_confirmed_action("financial_manager", "watchlist_manager.add", {"code": "X"})
    assert failure["error_code"] == "FINANCIAL_MANAGER_EXECUTION_FAILED"
    assert failure["data"]["dependency"] == "financial_manager"
    assert "fake-test-credential" not in str(failure)
    with pytest.raises(asyncio.CancelledError):
        await execute_confirmed_action("financial_manager", "watchlist_manager.remove", {"code": "X"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target, action, error",
    [
        ("browser", "navigate", "BROWSER_INTENT_SCOPE_BLOCKED"),
        ("file", "write", "FILE_INTENT_SCOPE_BLOCKED"),
        ("terminal", "run", "TERMINAL_INTENT_SCOPE_BLOCKED"),
        ("process", "kill", "PROCESS_INTENT_SCOPE_BLOCKED"),
        ("code", "execute_python", "CODE_INTENT_SCOPE_BLOCKED"),
    ],
)
async def test_execution_requires_matching_issuer_before_runtime_use(target, action, error):
    response = await execute_confirmed_action(target, action, {f"_created_by_agent_{target}_tool": "agent_other"})
    assert response["error_code"] == error
    assert response["meta"]["action_intent_guard"]["blocked"] is True
    assert response["meta"]["side_effect"]["confirmation_required"] is True
    assert "_created_by_agent_" not in str(response)


@pytest.mark.asyncio
async def test_borrowed_runtime_receives_only_approved_process_action_and_scoped_control():
    async def call_tool(name, payload):
        return {"success": True, "data": [name, payload, control_context_reason()], "error": None}

    runtime = SimpleNamespace(tool_registry=SimpleNamespace(call_tool=call_tool))
    args = {
        "_created_by_agent_process_tool": "agent_process",
        "_state_path": "internal",
        "_workspace_roots": ["internal"],
        "action": "kill",
        "process_id": "synthetic",
    }
    response = await execute_confirmed_action("process", "watch", args, runtime=runtime)
    assert response["data"] == [
        "agent_process",
        {"action": "watch", "process_id": "synthetic"},
        "action_intent.process_control",
    ]
    assert control_context_reason() is None
    assert args["action"] == "kill"


@pytest.mark.asyncio
async def test_tool_capture_is_per_registration_even_when_names_collide():
    from aiask_agent.adapters.registered_tools import bind_tool, resolve_result

    def registrar(tag):
        def register(mcp):
            @mcp.tool()
            def echo(**fields):
                return {"tag": tag, "fields": fields}

        return register

    first = bind_tool(registrar("first"), "echo")
    second = bind_tool(registrar("second"), "echo")
    assert await resolve_result(first(code="X")) == {"tag": "first", "fields": {"code": "X"}}
    assert await resolve_result(second(code="Y")) == {"tag": "second", "fields": {"code": "Y"}}
    with pytest.raises(RuntimeError, match="echo was not registered"):
        bind_tool(lambda _: None, "echo")


@pytest.mark.asyncio
async def test_execution_plan_requires_a_manager_accepting_explicit_dry_run(monkeypatch):
    def register(mcp):
        @mcp.tool
        def execution_manager(*, action, params):
            pytest.fail("dropping the dry_run keyword would silently change the manager's contract")

    _register_manager(monkeypatch, "execution_manager", register)
    response = await execute_confirmed_action(
        "financial_manager", "execution_manager.create_plan", {"code": "X", "quantity": 1}
    )
    assert response["success"] is False
    assert response["error_code"] == "FINANCIAL_MANAGER_EXECUTION_FAILED"
    assert "dry_run" in response["error"]


@pytest.mark.asyncio
async def test_incubation_dry_run_bootstraps_before_building_an_isolated_runner(monkeypatch):
    from aiask_agent.adapters.actions.factory import _execute_incubation_factory

    calls = []

    async def run_once():
        calls.append("run")
        return {"mode": "dry_run"}

    def build(*, dry_run):
        calls.append(("build", dry_run))
        return SimpleNamespace(run_once=run_once)

    monkeypatch.setitem(
        sys.modules,
        "strategy_factory.runtime.default_bootstrap",
        SimpleNamespace(ensure_default_runtime_services=lambda: calls.append("bootstrap")),
    )
    monkeypatch.setitem(
        sys.modules,
        "strategy_factory.runtime.incubation",
        SimpleNamespace(build_incubation_runtime=build),
    )
    result = await _execute_incubation_factory("dry_run", {})
    assert calls == ["bootstrap", ("build", True), "run"]
    assert result == {"success": True, "data": {"mode": "dry_run"}, "error": None}
