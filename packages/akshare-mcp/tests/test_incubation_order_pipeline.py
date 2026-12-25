"""Paper order decisions, write ordering and failure boundaries."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from akshare_mcp.services import incubation


DAY = date(2026, 6, 18)


def _host(signals, *, holdings=(), trades=()):
    db = SimpleNamespace(
        get_signals=AsyncMock(return_value=signals),
        list_strategy_paper_orders=AsyncMock(return_value=[]),
        list_paper_positions=AsyncMock(return_value=holdings),
        list_strategy_trade_positions=AsyncMock(return_value=trades),
        save_strategy_domain_event=AsyncMock(),
        save_paper_order=AsyncMock(side_effect=lambda order: {**order, 'id': 7}),
        save_strategy_trade_position=AsyncMock(),
    )
    service = incubation.StrategyIncubationService()
    service.ensure_account = AsyncMock(return_value={'account': {'id': 'a'}})
    service._price_on_or_before = AsyncMock(return_value=10.0)
    return db, service


@pytest.mark.asyncio
async def test_runtime_reduction_precedes_entries_and_reserves_sell_key(monkeypatch):
    db, service = _host(
        [{'code': 'B', 'signal': 1}, {'code': 'A', 'signal': -1}, {'code': 'C', 'signal': 1}],
        holdings=[{'stock_code': 'A', 'quantity': 500, 'cost_price': 12}],
        trades=[{'code': 'A', 'status': 'open', 'position_id': 'pa', 'entry_order_id': 'orig'}],
    )
    playbook = {
        'adverse_move_policy': {'loss_bands': [{'threshold_pct': 0.05, 'action': 'reduce'}]},
        'entry_policy': {'order_style': 'marketable_limit', 'max_slippage_bps': 10},
    }
    monkeypatch.setattr(incubation, '_runtime_playbook_for_strategy', lambda strategy: playbook)
    monkeypatch.setattr(incubation, '_resolve_strategy_target_codes', lambda strategy: {'A', 'B'})
    monkeypatch.setattr(incubation, '_build_position_id', lambda *args: 'pb')
    monkeypatch.setattr(incubation, 'build_signal_evidence_records', lambda *args, **kw: [{'evidence_id': 'eb'}])
    writes = []

    async def save_order(order):
        writes.append(('order', order['position_id']))
        return {**order, 'id': len(writes)}

    async def save_evidence(row):
        writes.append(('evidence', row['code']))

    async def save_position(row):
        writes.append((row['status'], row['entry_order_id']))

    db.save_paper_order = save_order
    db.save_strategy_signal_evidence = save_evidence
    db.save_strategy_trade_position = save_position
    result = await service.sync_signals_to_orders(db, {'id': 's'}, DAY)

    assert writes == [
        ('order', 'pa'), ('evidence', 'A'), ('pending_exit', 'orig'),
        ('order', 'pb'), ('pending_entry', '4'), ('evidence', 'B'),
    ]
    assert [(o['direction'], o['shares'], o['price']) for o in result['orders']] == [
        ('sell', 200, 9.99), ('buy', 1200, 10.01),
    ]
    assert result['orders'][0]['reason'] == 'runtime_playbook_reduce'
    assert result['skip_reason_counts'] == {'duplicate_order': 1}
    assert db.save_strategy_domain_event.await_args.args[0]['payload']['codes'] == ['A', 'B']


@pytest.mark.asyncio
async def test_pending_cooldown_and_failed_persistence_keep_distinct_reasons():
    db, service = _host(
        [{'code': code, 'signal': 1} for code in ('pending', 'closed', 'retry', 'retry', 'limit')],
        trades=[{'code': 'closed', 'status': 'closed', 'exit_ts': '2026-06-17T11:00:00Z'}],
    )
    service._carried_pending_keys = AsyncMock(return_value={('pending', 'buy')})
    db.save_paper_order.side_effect = [None, {'id': 42, 'code': 'retry'}]
    strategy = {'id': 's', 'runtime_playbook': {
        'position_policy': {'max_concurrent_positions': 1}, 'reentry_policy': {'cooldown_days': 1},
    }}
    result = await service.sync_signals_to_orders(db, strategy, DAY)

    assert result['orders'] == [{'id': 42, 'code': 'retry'}]
    assert result['skip_reason_counts'] == {
        'order_already_pending': 1, 'cooldown_active': 1,
        'order_persist_failed': 1, 'max_concurrent_positions_reached': 1,
    }
    db.save_strategy_trade_position.assert_awaited_once()
    assert db.save_strategy_trade_position.await_args.args[0]['entry_order_id'] == '42'


@pytest.mark.asyncio
async def test_processing_stops_failed_strategy_before_settlement_but_runs_next(monkeypatch):
    db, service = _host([{'code': 'A', 'signal': 1}])
    db.save_paper_order.side_effect = [RuntimeError('save failed'), {'id': 1, 'code': 'A'}]
    service.settle_orders = AsyncMock(return_value={'filled_count': 0})
    service.record_metrics = AsyncMock(return_value={'decision': 'observe'})
    monkeypatch.setattr(incubation, '_runtime_execution_guard', lambda strategy: {
        'allow_signal_entries': False, 'allow_observe_paper_entries': True,
    })
    result = await service.process_strategies(db, [{'id': 'bad'}, {'id': 'good'}], DAY)

    assert result['items'][0] == {'strategy_id': 'bad', 'error': 'save failed'}
    assert result['items'][1]['decision'] == 'observe'
    assert result['orders_created'] == result['metrics_recorded'] == 1
    assert db.save_paper_order.await_args.args[0]['source'] == 'observe_paper_diagnostic'
    service.settle_orders.assert_awaited_once()
    assert service.settle_orders.await_args.args[1]['id'] == 'good'


@pytest.mark.asyncio
@pytest.mark.parametrize("with_history", [False, True])
async def test_first_lot_scaling_never_recapitalizes_an_account_with_history(monkeypatch, with_history):
    monkeypatch.setenv("INCUBATION_PAPER_MIN_LOT_CAPITAL_SCALE_ENABLED", "1")
    db, service = _host([{"code": "A", "signal": 1}])
    db.list_strategy_paper_trades = AsyncMock(return_value=[{"code": "B"}] if with_history else [])
    service._price_on_or_before = AsyncMock(return_value=300.0)
    saved_accounts = []

    async def save_account(_db, account):
        saved_accounts.append(account)
        return dict(account)

    service._save_strategy_account = save_account
    result = await service.sync_signals_to_orders(db, {"id": "s"}, DAY)
    if with_history:
        assert saved_accounts == []
        assert not result["capital_scaled_for_min_lot"]
        assert result["orders"] == []
        assert result["skip_reason_counts"] == {"min_lot_unaffordable": 1}
    else:
        assert [a["total_value"] for a in saved_accounts] == [120000.0]
        assert result["capital_scaled_for_min_lot"]
        assert result["capital_scale_events"][0]["previous_capital"]["current_capital"] == 100000.0
        assert [o["shares"] for o in result["orders"]] == [100]


@pytest.mark.parametrize(("quantity", "prior_exit", "expected"), [
    (100, 0, ("runtime_playbook_reduce", 100)),
    (500, 0, ("runtime_playbook_reduce", 200)),
    (500, 100, ("runtime_playbook_sell", 500)),
])
def test_loss_bands_only_reduce_once_and_roll_up_odd_lots(quantity, prior_exit, expected):
    from akshare_mcp.services.incubation.policy import OrderPolicy

    policy = OrderPolicy.from_playbook({"adverse_move_policy": {"loss_bands": [
        {"threshold_pct": 0.2, "action": "sell"},
        {"threshold_pct": 0.1, "action": "reduce"},
    ]}})
    position = {"cost_price": 10.0, "quantity": quantity}
    assert policy.exit_decision(position, {"exit_shares": prior_exit}, 7.0, DAY) == expected
    assert policy.exit_decision(position, {}, 10.0, DAY) is None


def test_signal_and_forced_exit_use_distinct_default_order_styles():
    from akshare_mcp.services.incubation.policy import order_price

    assert order_price(9.0, "sell", "limit", 20) == 9.0
    assert order_price(9.0, "sell", "marketable_limit", 20) == 8.982
    assert order_price(9.0, "buy", "marketable_limit", 20) == 9.018
    assert order_price(9.0, "sell", "marketable_limit", 11000) == 0.0


def test_valuation_does_not_relabel_stale_nav_or_measure_with_short_history():
    from akshare_mcp.services.incubation.metrics import measure_nav

    yesterday = date(2026, 6, 17)
    rows = [{"nav_date": yesterday, "total_value": 1000, "cash": 500, "daily_return": 0.02}]
    old = measure_nav(rows, DAY, as_day=lambda value: value)
    assert (old.as_of_date, old.is_current, old.total_value, old.cash) == (yesterday, False, None, None)
    assert old.max_drawdown is old.sharpe_ratio is None

    rows.insert(0, {"nav_date": DAY, "total_value": 900, "cash": 400, "daily_return": -0.1})
    current = measure_nav(rows, DAY, as_day=lambda value: value)
    assert current.is_current and current.max_drawdown == pytest.approx(0.1)
    assert current.sharpe_ratio is None
    assert current.total_value == 900 and current.cash == 400


@pytest.mark.asyncio
async def test_missing_nav_in_settlement_keeps_cash_but_records_no_marked_balance():
    service = incubation.StrategyIncubationService()
    service.ensure_account = AsyncMock(return_value={"account": {"id": "a", "current_capital": 75.0}})
    service._list_settleable_orders = AsyncMock(return_value=[])
    service._list_positions = AsyncMock(return_value=[
        {"stock_code": "A", "quantity": 100, "current_price": 4.0, "cost_price": 3.0}
    ])
    service._mark_on_or_before = AsyncMock(return_value=None)
    writes = []

    async def save(_db, row):
        writes.append(row)
        return row

    service._save_position = save
    service._save_strategy_account = save
    result = await service.settle_orders(SimpleNamespace(), {"id": "s"}, DAY)
    assert result["nav_status"] == "unmeasurable"
    assert result["unmarked_codes"] == ["A"]
    assert result["market_value"] is result["nav_snapshot"] is None
    assert result["cash"] == 75
    assert writes[-1] == {"id": "a", "current_capital": 75.0}


@pytest.mark.asyncio
async def test_partial_fold_preserves_previous_counters_and_reports_incomplete_accounts():
    from contextlib import asynccontextmanager

    from akshare_mcp.services.incubation.metrics import _execution_summary

    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(
            fetchval=AsyncMock(return_value=False),
            fetch=AsyncMock(return_value=[{"account_id": "extra"}]),
            fetchrow=AsyncMock(side_effect=[
                {"total_orders": 5, "filled_orders": 3},
                {"total_trades": 2, "trade_amount": "invalid"},
            ]),
        )

    summary, counted, active, errors = await _execution_summary(
        SimpleNamespace(acquire=acquire), {"id": "s"}, "primary", {"total_orders": 2, "trade_amount": 42.0}
    )
    assert summary == {"total_orders": 7, "filled_orders": 3, "total_trades": 2, "trade_amount": 42.0}
    assert counted == ["primary"]
    assert active == ["primary", "extra"]
    assert len(errors) == 1 and errors[0].startswith("fold_accounts:ValueError:")


@pytest.mark.asyncio
async def test_policy_shape_errors_precede_guard_and_database_reads(monkeypatch):
    from unittest.mock import Mock

    db, service = _host([])
    guard = Mock(side_effect=AssertionError("guard must follow policy validation"))
    monkeypatch.setattr(incubation, "_runtime_execution_guard", guard)
    with pytest.raises(TypeError):
        await service.sync_signals_to_orders(db, {"id": "s", "runtime_playbook": {"entry_policy": 1}}, DAY)
    guard.assert_not_called()
    db.get_signals.assert_not_awaited()


@pytest.mark.asyncio
async def test_order_policy_snapshot_precedes_async_signal_read():
    db, service = _host([])
    sizing = {"base_budget_pct": 0.15}

    async def signals(*args, **kwargs):
        sizing["base_budget_pct"] = 0.08
        return [{"code": "A", "signal": 1}]

    db.get_signals = signals
    strategy = {"id": "s", "runtime_playbook": {"position_policy": sizing}}
    batch = await service.sync_signals_to_orders(db, strategy, DAY)
    assert [row["shares"] for row in batch["orders"]] == [1500]


@pytest.mark.asyncio
async def test_risk_read_errors_precede_final_metric_formatting(monkeypatch):
    from aiask_quant_core import market_session
    from akshare_mcp.services import strategy_lifecycle_shared

    monkeypatch.setattr(market_session, "resolve_session_date", AsyncMock(return_value={"date": DAY}))
    monkeypatch.setattr(strategy_lifecycle_shared, "build_incubation_overview", AsyncMock(return_value={}))
    db, service = _host([])
    db.get_paper_nav_rows = AsyncMock(return_value=[{"nav_date": DAY, "total_value": 900}])
    db.get_paper_order_summary = AsyncMock(return_value={"total_orders": "invalid"})
    db.get_signal_stats = AsyncMock(return_value={})
    db.get_strategy_metrics = AsyncMock(return_value=[])
    db.list_strategy_runtime_risk_events = AsyncMock(side_effect=RuntimeError("risk read"))
    db.save_strategy_incubation_metric = AsyncMock()
    with pytest.raises(RuntimeError, match="risk read"):
        await service.record_metrics(db, {"id": "s"}, DAY)
    db.save_strategy_incubation_metric.assert_not_awaited()
