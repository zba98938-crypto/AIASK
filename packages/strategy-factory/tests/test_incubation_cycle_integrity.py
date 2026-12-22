"""Failure injection for the canonical cycle using a private SQLite ledger."""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from strategy_factory.application.incubation import orchestrator
from strategy_factory.runtime.incubation import build_incubation_runtime


@pytest.fixture
def support(tmp_path, monkeypatch):
    for name in ("DAILY_PREDICTION", "HORIZON_SCORING", "CALIBRATION", "SELECTIVE_GATE"):
        monkeypatch.setenv(f"STRATEGY_FACTORY_{name}_ENABLED", "0")
    database = tmp_path / "cycle.sqlite3"
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE committed (operation TEXT PRIMARY KEY, amount INTEGER)")
    db = SimpleNamespace(database=database, close=AsyncMock())
    return SimpleNamespace(
        get_db=AsyncMock(return_value=db),
        get_read_only_db=AsyncMock(return_value=db),
        scan_and_accept_strategies=AsyncMock(return_value={"accepted_count": 1}),
        run_recompile_remediation=AsyncMock(return_value={}),
        list_incubating_strategies=AsyncMock(return_value=[{"id": "s1"}]),
        list_paper_observation_strategies=AsyncMock(return_value=[]),
        list_diagnostic_observation_strategies=AsyncMock(return_value=[]),
        generate_signals=AsyncMock(return_value={"signals_generated": 1, "signal_date": "2026-06-01"}),
        write_daily_predictions=AsyncMock(return_value={"written": 1}),
        settle_strategy_orders=AsyncMock(return_value={"filled_count": 3, "rejected_count": 0}),
        verify_forward_returns=AsyncMock(return_value={"verified_count": 1}),
        record_metrics=AsyncMock(return_value={"id": 1}),
        verify_trade_predictions=AsyncMock(return_value={}),
        run_pipeline=AsyncMock(return_value={"auto_promoted": 1}),
        generate_hit_rate_report=AsyncMock(return_value={}),
        write_feedback=AsyncMock(return_value={}),
        run_accelerator=AsyncMock(return_value={"promoted_count": 0}),
        monitor_alerts=AsyncMock(return_value={}),
    )


@pytest.mark.asyncio
async def test_overlapping_cohorts_emit_once_and_leave_host_rows_unchanged(support, monkeypatch):
    monkeypatch.setenv("STRATEGY_FACTORY_DAILY_PREDICTION_ENABLED", "1")
    support.list_paper_observation_strategies.return_value = [{"id": "s1"}, {"id": "s2"}]
    support.list_diagnostic_observation_strategies.return_value = [{"id": "s1"}, {"id": "s3"}]
    runtime = build_incubation_runtime(support=support)
    result = await runtime.run_once(trigger="manual")
    assert result["status"] == "completed"
    for method in (support.generate_signals, support.write_daily_predictions,
                   support.verify_forward_returns, support.record_metrics):
        assert [c.args[1]["id"] for c in method.await_args_list] == ["s1", "s2", "s3"]
    assert [c.args[1]["id"] for c in support.settle_strategy_orders.await_args_list] == ["s1", "s2"]
    assert [s["id"] for s in support.run_pipeline.await_args.args[1]] == ["s1", "s2"]
    assert result["settlement"]["filled"] == result["paper_orders_filled"] == 6
    assert result["settlement"]["rejected"] == 0
    assert support.list_incubating_strategies.return_value == [{"id": "s1"}]
    support.list_incubating_strategies.return_value = []
    support.list_paper_observation_strategies.return_value = []
    support.list_diagnostic_observation_strategies.return_value = []
    second = await runtime.run_once()
    assert second["settlement"] == {"evaluated": 0, "filled": 0, "rejected": 0, "errors": 0, "items": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["timeout", "exception"])
@pytest.mark.parametrize("hook,key", [
    ("settle_strategy_orders", "paper_orders_filled"),
    ("run_pipeline", "strategies_promoted"),
    ("scan_and_accept_strategies", "strategies_intake"),
    ("write_daily_predictions", "daily_predictions"),
    ("record_metrics", "verification"),
])
async def test_commit_before_failure_keeps_count_unknown_and_retry_idempotent(support, monkeypatch, outcome, hook, key):
    monkeypatch.setenv("STRATEGY_FACTORY_DAILY_PREDICTION_ENABLED", "1")
    monkeypatch.setattr(orchestrator, "BATCH_TIMEOUT_SEC", .05)
    monkeypatch.setattr(orchestrator, "STRATEGY_TIMEOUT_SEC", .05)
    writer = getattr(support, hook)

    async def save(db, *_args):
        with sqlite3.connect(db.database) as conn:
            conn.execute("INSERT OR IGNORE INTO committed VALUES (?, 1)", (hook,))
        if writer.await_count == 1:
            if outcome == "timeout":
                await asyncio.Event().wait()
            raise RuntimeError("aborted after commit")
        return writer.return_value

    writer.side_effect = save
    runtime = build_incubation_runtime(support=support)
    result = await runtime.run_once()
    assert result["status"] in {"partial", "failed"}
    if key in {"daily_predictions", "verification"}:
        field = "written" if key == "daily_predictions" else "metrics_recorded"
        assert result[key][field] is None
        assert result[key][field + "_reason"]
    else:
        assert result[key] is None
        assert result[key + "_reason"]
    if hook == "settle_strategy_orders":
        assert result["paper_orders_rejected"] is None
        assert result["settlement"]["errors"] == 1
        assert result["settlement"]["filled"] is None
        assert support.run_pipeline.await_args.args[1] == []
    assert (await runtime.run_once())["status"] == "completed"
    assert writer.await_count == 2
    with sqlite3.connect(support.get_db.return_value.database) as conn:
        assert list(conn.execute("SELECT * FROM committed")) == [(hook, 1)]


@pytest.mark.asyncio
async def test_reported_partial_settlement_preserves_known_count_and_reason(support):
    support.settle_strategy_orders.return_value = {
        "status": "partial", "filled_count": 2,
        "rejected_count": None, "rejected_count_reason": "write_not_acknowledged",
    }
    result = await build_incubation_runtime(support=support).run_once()
    assert result["status"] == "failed"
    assert result["paper_orders_filled"] == 2
    assert result["paper_orders_rejected"] is None
    assert result["paper_orders_rejected_reason"] == "write_not_acknowledged"
    assert result["settlement"]["filled"] == 2
    assert support.run_pipeline.await_args.args[1] == []


@pytest.mark.asyncio
async def test_dry_run_cancelled_during_session_lookup_closes_read_only_handle(support, monkeypatch):
    from aiask_quant_core import market_session

    started = asyncio.Event()

    async def read_session(_db):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(market_session, "resolve_session_date", read_session)
    task = asyncio.create_task(build_incubation_runtime(support=support, dry_run=True).run_once())
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    support.get_read_only_db.return_value.close.assert_awaited_once()
    support.get_db.assert_not_awaited()
    support.scan_and_accept_strategies.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_writer_stops_the_cycle_without_promoting_or_closing_host_db(support):
    started = asyncio.Event()

    async def wait_for_ack(db, *_args):
        with sqlite3.connect(db.database) as conn:
            conn.execute("INSERT INTO committed VALUES ('settlement', 1)")
        started.set()
        await asyncio.Event().wait()

    support.settle_strategy_orders.side_effect = wait_for_ack
    task = asyncio.create_task(build_incubation_runtime(support=support).run_once())
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    support.settle_strategy_orders.assert_awaited_once()
    support.run_pipeline.assert_not_awaited()
    support.get_db.return_value.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_daemon_stops_owned_resources_when_start_is_cancelled(support):
    support.start_paper_runtime = AsyncMock(side_effect=asyncio.CancelledError())
    support.stop_paper_runtime = AsyncMock()
    with pytest.raises(asyncio.CancelledError):
        await build_incubation_runtime(support=support).run_daemon(max_cycles=0)
    support.stop_paper_runtime.assert_awaited_once()
    support.get_db.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_diagnostic_stage_does_not_enter_execution_cohort(support):
    support.list_incubating_strategies.return_value = [{"id": "d1", "_intake_stage": "diagnostic"}]
    await build_incubation_runtime(support=support).run_once()
    support.settle_strategy_orders.assert_not_awaited()
    assert support.run_pipeline.await_args.args[1] == []
    assert support.run_accelerator.await_args.args[1] == []


@pytest.mark.asyncio
async def test_partial_prediction_never_hides_writer_error(support, monkeypatch):
    monkeypatch.setenv("STRATEGY_FACTORY_DAILY_PREDICTION_ENABLED", "1")
    support.write_daily_predictions.return_value = {
        "status": "partial", "written": None, "written_reason": "late_write_unconfirmed",
        "predictions": [{"target_trading_date": date(2026, 6, 2)}],
    }
    outcome = await build_incubation_runtime(support=support).run_once()
    assert outcome["status"] == "partial"
    assert outcome["daily_predictions"]["written"] is None
    assert outcome["daily_predictions"]["written_reason"] == "late_write_unconfirmed"
    assert outcome["daily_predictions"]["target_dates"] == ["2026-06-02"]


def test_explicit_support_provider_injection_is_isolated_from_the_global_registry(monkeypatch, support):
    from strategy_factory.contracts.dependencies import RuntimeProviders
    from strategy_factory.runtime import incubation

    def forbidden():
        raise AssertionError("unexpected global registry access")

    monkeypatch.setattr(incubation, "get_incubation_runtime_support_factory", forbidden)
    calls = []

    def factory(*, dry_run, owns_paper_trading):
        calls.append((dry_run, owns_paper_trading))
        return support

    providers = RuntimeProviders(incubation_runtime_support_factory=factory)
    runtime = build_incubation_runtime(providers=providers, dry_run=True, owns_paper_trading=False)
    assert runtime.preflight()["orchestrator_ready"]
    assert calls == [(True, False)]
    with pytest.raises(RuntimeError, match="missing_provider=incubation_runtime_support_factory"):
        build_incubation_runtime(providers=RuntimeProviders())


@pytest.mark.asyncio
async def test_failed_phases_distinguish_unreported_totals_from_skipped_work(support):
    support.settle_strategy_orders.return_value = {"status": "ok", "filled_count": 0}
    support.generate_signals.return_value = {"orders_created": 0}
    support.generate_hit_rate_report.return_value = {"status": "partial", "reason": "partial_store"}
    result = await build_incubation_runtime(support=support).run_once()
    assert result["paper_orders_filled"] == 0
    assert result["paper_orders_rejected"] is None
    assert result["paper_orders_rejected_reason"] == "rejected_count_not_reported"
    assert result["signals_generated"] is None and result["signals_generated_reason"] == "signals_generated_not_reported"
    # This strategy cannot be processed without an acknowledged rejected count.
    assert result["status"] == "failed"
    assert support.run_pipeline.await_args.args[1] == []
    support.write_feedback.assert_not_awaited()


@pytest.mark.asyncio
async def test_settlement_without_an_acknowledgement_cannot_promote(support):
    support.settle_strategy_orders.return_value = None
    result = await build_incubation_runtime(support=support).run_once()
    assert result["status"] == "failed"
    assert result["paper_orders_filled"] is result["paper_orders_rejected"] is None
    assert result["settlement"]["errors"] == 1
    assert support.run_pipeline.await_args.args[1] == []


@pytest.mark.asyncio
async def test_uncertain_metric_and_settlement_counts_do_not_promote_without_a_status_field(support):
    support.settle_strategy_orders.return_value = {
        "filled_count": None, "filled_count_reason": "unconfirmed", "rejected_count": 0,
    }
    support.record_metrics.return_value = {"metrics_recorded": None, "metrics_recorded_reason": "unconfirmed"}
    result = await build_incubation_runtime(support=support).run_once()
    assert result["status"] == "failed"
    assert result["paper_orders_filled"] is None and result["paper_orders_rejected"] == 0
    assert result["verification"]["metrics_recorded"] is None
    assert support.run_pipeline.await_args.args[1] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ack",
    [
        {},
        {"status": "ok"},
        {"filled_count": 1},
        {"rejected_count": 0},
        {"filled_count": "bad", "rejected_count": 0},
        {"filled_count": -1, "rejected_count": 0},
    ],
)
async def test_incomplete_settlement_is_unknown_and_excluded_from_promotion(support, ack):
    support.settle_strategy_orders.return_value = ack
    result = await build_incubation_runtime(support=support).run_once()
    assert result["status"] == "failed"
    assert result["settlement"]["errors"] == 1
    assert result["paper_orders_filled"] is None or result["paper_orders_rejected"] is None
    assert support.run_pipeline.await_args.args[1] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ack", [{"filled_count": 0, "rejected_count": 0}, {"status": "skipped", "reason": "no_orders"}]
)
async def test_explicit_zero_and_skipped_settlement_still_allow_processing(support, ack):
    support.settle_strategy_orders.return_value = ack
    result = await build_incubation_runtime(support=support).run_once()
    assert result["status"] == "completed"
    assert result["paper_orders_filled"] == result["paper_orders_rejected"] == 0
    assert [item["id"] for item in support.run_pipeline.await_args.args[1]] == ["s1"]
