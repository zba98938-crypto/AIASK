"""The original incubation module remains the patch point for service integrations."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from akshare_mcp.services import incubation


def test_account_risk_and_exit_lineage_use_the_same_playbook_hook(monkeypatch):
    playbook = {
        "exit_policy": {"initial_stop_loss_pct": 0.043},
        "position_policy": {"max_position_pct": 0.15},
        "source_trade_step_ids": ["exit_stop_loss"],
    }
    monkeypatch.setattr(incubation, "_runtime_playbook_for_strategy", lambda strategy: playbook)
    strategy = {"risk_rules": '{"max_drawdown_pct": 12}'}
    assert incubation._strategy_account_risk_rules(strategy) == {
        "stop_loss_pct": 4.3,
        "max_position_pct": 15.0,
        "max_drawdown_pct": 12,
    }
    lineage = incubation._runtime_action_lineage(strategy, "runtime_playbook_stop_loss")
    assert lineage["applied_trade_step_id"] == "exit_stop_loss"


@pytest.mark.asyncio
async def test_settlement_calls_the_audit_hook_after_fill_before_mark_and_nav(monkeypatch):
    service = incubation.StrategyIncubationService()
    day = date(2026, 5, 12)
    order = {
        "id": 37, "account_id": "acct", "code": "600123", "direction": "buy",
        "signal_date": "2026-05-11", "shares": 100, "status": "pending",
    }
    writes = []

    def writer(name):
        async def save(*args):
            writes.append(name)
            return args[-1]

        return save

    db = SimpleNamespace(
        list_strategy_paper_orders=AsyncMock(side_effect=[[order], []]),
        list_paper_positions=AsyncMock(return_value=[]),
        get_klines=AsyncMock(return_value=[{"date": day, "open": 9.0, "close": 10.0}]),
        save_paper_position=writer("position"),
        save_paper_trade=writer("trade"),
        update_paper_order=writer("order"),
        save_paper_nav=writer("nav"),
        save_paper_account=writer("account"),
    )
    account = {"id": "acct", "current_capital": 1000.0}
    monkeypatch.setattr(service, "ensure_account", AsyncMock(return_value={"account": account}))
    audit = AsyncMock(side_effect=writer("audit"))
    monkeypatch.setattr(incubation, "_record_trade_audit_fill", audit)
    result = await service.settle_orders(db, {"id": "s"}, day)
    assert writes == ["position", "trade", "order", "audit", "position", "nav", "account"]
    audit.assert_awaited_once()
    _, updated, trade = audit.await_args.args
    assert (updated["status"], trade["source_order_id"], trade["price"]) == ("filled", "37", 9.0)
    assert result["cash"] == 99.73


@pytest.mark.asyncio
async def test_replay_uses_patched_target_resolution_and_service_day_processor(monkeypatch):
    service = incubation.StrategyIncubationService()
    day = date(2026, 5, 12)
    strategy = {"id": "s"}
    db = SimpleNamespace(
        get_signals=AsyncMock(return_value=[]),
        get_klines=AsyncMock(return_value=[{"date": day.isoformat()}]),
    )
    monkeypatch.setattr("aiask_quant_core.market_session.resolve_session_date", AsyncMock(return_value={"date": day}))
    monkeypatch.setattr(incubation, "_resolve_strategy_target_codes", lambda strategy: {"000111"})
    process = AsyncMock(return_value={"orders_created": 2})
    monkeypatch.setattr(service, "process_strategies", process)
    result = await service.replay_strategies_history(db, [strategy])
    db.get_klines.assert_awaited_once_with("000111", start_date=str(day), end_date=str(day))
    process.assert_awaited_once_with(db, [strategy], signal_date=day)
    assert result["orders_created"] == 2
