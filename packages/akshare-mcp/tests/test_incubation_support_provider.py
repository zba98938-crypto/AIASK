"""The host builder and the legacy runner must share the public cycle and services."""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import date, time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from akshare_mcp.integration.strategy_factory_support import (
    IncubationFactoryRunnerAdapter,
    build_incubation_support,
)
from akshare_mcp.services.incubation_factory.runner import IncubationFactoryRunner
from strategy_factory.runtime.incubation import (
    IncubationRuntimeSupport,
    LegacyIncubationProvider,
    build_incubation_runtime,
    resolve_incubation_support,
)


@pytest.fixture(autouse=True)
def toggles(monkeypatch):
    for name in ("DAILY_PREDICTION", "HORIZON_SCORING", "CALIBRATION", "SELECTIVE_GATE"):
        monkeypatch.setenv(f"STRATEGY_FACTORY_{name}_ENABLED", "0")


@pytest.mark.asyncio
async def test_both_existing_entrypoints_run_the_canonical_cycle_without_dispatching_the_old_loop(monkeypatch):
    from strategy_factory.application.incubation import IncubationOrchestrator

    deprecated = AsyncMock(side_effect=AssertionError("second cycle must not run"))
    assert not hasattr(IncubationFactoryRunner, "_run_once_impl")
    monkeypatch.setattr(IncubationFactoryRunner, "_run_once_impl", deprecated, raising=False)
    cycle = AsyncMock(return_value={"status": "completed", "run_id": "cycle-1"})
    monkeypatch.setattr(IncubationOrchestrator, "run_cycle", cycle)
    runner = IncubationFactoryRunner(dry_run=True)
    await runner.run_once()
    support = build_incubation_support(dry_run=True)
    await build_incubation_runtime(support=support).run_once()
    assert cycle.await_count == 2
    assert [c.kwargs for c in cycle.await_args_list] == [{"trigger": "scheduled", "dry_run": True}] * 2
    deprecated.assert_not_awaited()


@pytest.mark.asyncio
async def test_default_builder_is_independent_of_legacy_runner(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("default provider instantiated a runner")

    monkeypatch.setattr(IncubationFactoryRunner, "__init__", forbidden)
    support = build_incubation_support(dry_run=True, run_time=time(6, 35), auto_apply_review=False)
    assert isinstance(support, IncubationRuntimeSupport)
    assert resolve_incubation_support(support) is support
    assert not isinstance(support, LegacyIncubationProvider)
    assert support.dry_run and not support.owns_paper_trading
    assert support.run_time == time(6, 35) and not support.auto_apply_review
    await support.start_paper_runtime()
    await support.stop_paper_runtime()


@pytest.mark.asyncio
async def test_runner_and_adapter_resolve_to_direct_provider_and_do_not_leak_settlement_state(monkeypatch):
    runner = IncubationFactoryRunner(owns_paper_trading=False)
    support = resolve_incubation_support(runner)
    assert support is IncubationFactoryRunnerAdapter(runner)
    assert not isinstance(support, LegacyIncubationProvider)
    calls = []
    for name in ("get_db", "scan_and_accept_strategies", "run_recompile_remediation",
                 "cleanup_rejected_positions", "list_incubating_strategies",
                 "list_paper_observation_strategies", "list_diagnostic_observation_strategies",
                 "generate_signals", "settle_strategy_orders", "verify_forward_returns", "record_metrics",
                 "close_stale_paper_positions", "verify_trade_predictions", "run_execution_audit_acceptance",
                 "run_pipeline", "generate_hit_rate_report", "write_feedback", "run_accelerator", "monitor_alerts"):
        async def respond(*args, method=name, **kwargs):
            calls.append(method)
            if method == "get_db":
                return object()
            if method == "list_incubating_strategies":
                return [{"id": "s1"}] if calls.count("get_db") == 1 else []
            if method.startswith("list_"):
                return []
            if method == "settle_strategy_orders":
                return {"filled_count": 1, "rejected_count": 0}
            return {}
        monkeypatch.setattr(support, name, respond)
    first = await runner.run_once()
    assert first["settlement"]["filled"] == 1
    assert calls.index("cleanup_rejected_positions") < calls.index("generate_signals")
    assert calls.index("close_stale_paper_positions") < calls.index("run_execution_audit_acceptance")
    assert calls.index("run_execution_audit_acceptance") < calls.index("run_pipeline")
    assert (await runner.run_once())["settlement"]["items"] == []
    assert runner.status()["run_count"] == 2
    assert runner.status()["last_result_status"] == "completed"


@pytest.mark.asyncio
async def test_default_support_preserves_unknown_order_count_and_service_error(monkeypatch):
    unavailable = AsyncMock(side_effect=RuntimeError("lost acknowledgement"))
    monkeypatch.setattr("akshare_mcp.services.incubation.get_strategy_incubation_service",
                        lambda: SimpleNamespace(sync_signals_to_orders=unavailable))
    support = build_incubation_support(owns_paper_trading=False)
    result = await support.generate_signals(object(), {"id": "s1"})
    assert result["status"] == "failed"
    assert result["signals_generated"] is None
    assert result["orders_created"] is None
    assert "lost acknowledgement" in result["error"]
    unavailable.assert_awaited_once()


@pytest.mark.asyncio
async def test_prediction_retry_reuses_one_persisted_signal_and_one_row_per_symbol(tmp_path):
    path = tmp_path / "predictions.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE predictions (prediction_id TEXT PRIMARY KEY, day TEXT)")
    signal = {"signal_date": "2026-10-21", "code": "000001", "signal": 1}
    writes = []

    async def save(payload):
        writes.append(payload["prediction_id"])
        with sqlite3.connect(path) as conn:
            conn.execute("INSERT OR REPLACE INTO predictions VALUES (?, ?)",
                         (payload["prediction_id"], payload["contract_json"]["prediction_as_of"]))
        if len(writes) == 1:
            raise RuntimeError("lost acknowledgement")

    db = SimpleNamespace(
        get_signals=AsyncMock(return_value=[signal, dict(signal)]),
        get_klines=AsyncMock(return_value=[{"date": "2026-10-21", "close": 10},
                                           {"date": "2026-10-22", "close": 11}]),
        save_strategy_trade_prediction=save, fetch=AsyncMock(return_value=[]),
    )
    support = build_incubation_support(owns_paper_trading=False)
    support.generate_signals = AsyncMock(side_effect=AssertionError("prediction must not regenerate signals"))
    first = await support.write_daily_predictions(db, {"id": "s1"}, signal)
    assert first["status"] == "degraded"
    assert first["written"] is None and first["written_reason"]
    assert len(writes) == 1
    retry = await support.write_daily_predictions(db, {"id": "s1"}, signal)
    assert retry["written"] == 1
    assert len(writes) == 2 and writes[0] == writes[1]
    support.generate_signals.assert_not_awaited()
    with sqlite3.connect(path) as conn:
        assert list(conn.execute("SELECT day FROM predictions")) == [("2026-10-21",)]


@pytest.mark.asyncio
async def test_backfill_type_error_after_write_never_invokes_the_writer_twice(monkeypatch):
    monkeypatch.setenv("INCUBATION_FACTORY_EXECUTION_AUDIT_NATIVE_EVIDENCE_BACKFILL_ENABLED", "1")
    runner = IncubationFactoryRunner(owns_paper_trading=False)
    backfill = AsyncMock(side_effect=TypeError("committed before decoding response"))
    db = SimpleNamespace(
        backfill_strategy_signal_evidence_native=backfill,
        list_strategy_paper_trades=AsyncMock(return_value=[{"id": 1}]),
        list_strategy_signal_evidence=AsyncMock(return_value=[]),
    )
    result = await runner._run_native_execution_evidence_backfill(db, strategies=[{"id": "s1"}])
    backfill.assert_awaited_once()
    assert result["status"] == "error" and result["saved_row_count"] is None


@pytest.mark.asyncio
async def test_cleanup_exposes_uncertain_settlement_without_deleting_position(monkeypatch):
    monkeypatch.setenv("INCUBATION_FACTORY_REJECTED_POSITION_CLEANUP_ENABLED", "1")
    service = SimpleNamespace(
        force_close_open_positions=AsyncMock(return_value={"created_count": 1}),
        settle_orders=AsyncMock(side_effect=TimeoutError("settlement unknown")),
    )
    monkeypatch.setattr("akshare_mcp.services.incubation.get_strategy_incubation_service", lambda: service)
    def forbidden_cleanup():
        pytest.fail("cannot orphan an unconfirmed position")

    db = SimpleNamespace(
        acquire=forbidden_cleanup,
        list_strategy_trade_positions=AsyncMock(return_value=[{"strategy_id": "s1", "code": "a"}]),
        get_strategy=AsyncMock(return_value={"id": "s1", "status": "rejected"}),
    )
    result = await IncubationFactoryRunner()._run_rejected_strategy_position_cleanup(db, as_of=date(2026, 10, 21))
    assert result["status"] == "partial"
    assert result["orders_created"] == 1
    assert result["orders_filled"] is None and result["rejected_orders"] is None
    assert result["orders_filled_reason"] and result["items"][0]["filled_count"] is None
    assert result["orphaned_positions"] == 0
    service.settle_orders.assert_awaited_once()


@pytest.mark.asyncio
async def test_default_read_only_db_closes_if_bootstrap_is_cancelled(monkeypatch, tmp_path):
    from aiask_quant_core.storage import sqlite

    db = SimpleNamespace(initialize=AsyncMock(side_effect=asyncio.CancelledError), close=AsyncMock())
    monkeypatch.setattr("akshare_mcp.storage.get_db", lambda: SimpleNamespace(path=tmp_path / "store.sqlite3"))
    monkeypatch.setattr(sqlite, "SQLiteAdapter", lambda *, path, read_only: db if read_only else None)
    with pytest.raises(asyncio.CancelledError):
        await build_incubation_support(dry_run=True).get_read_only_db()
    db.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_legacy_provider_name_delegates_real_metric_and_report_calls():
    from akshare_mcp.providers import IncubationProviderImpl

    host = build_incubation_support()
    host.record_metrics = AsyncMock(return_value={"id": 43})
    host.generate_hit_rate_report = AsyncMock(return_value={"summary": {"total_with_signals": 1}})
    db = object()
    legacy = IncubationProviderImpl(db_provider=lambda: db, support=host)
    row = {"id": "s1"}
    verified = {"strategy_id": "s1", "primary_hit_rate": .7}
    assert await legacy.get_db() is db
    assert await legacy.record_metrics(db, row, verified) == {"id": 43}
    host.record_metrics.assert_awaited_once_with(db, row, verified)
    report = await legacy.generate_hit_rate_report(db, [row], [verified])
    assert report["summary"]["total_with_signals"] == 1
    host.generate_hit_rate_report.assert_awaited_once_with(
        db, [row], {"s1": verified}, {}, trade_prediction_result={}, persist=False,
    )


@pytest.mark.asyncio
async def test_positive_reply_with_zero_count_never_falls_back_to_an_older_count(monkeypatch):
    from akshare_mcp.services.incubation_factory.signal_generator import SignalGenerator

    sync = AsyncMock(return_value={"signals_generated": 0, "orders_created": 0, "created_count": 8})
    monkeypatch.setattr("akshare_mcp.services.incubation.get_strategy_incubation_service",
                        lambda: SimpleNamespace(sync_signals_to_orders=sync))
    row = {"id": "duplicate"}
    result = await SignalGenerator().generate_batch(object(), [row, row], signal_date=date(2026, 10, 21))
    assert result["total_orders"] == result["total_signals"] == 0
    sync.assert_awaited_once()


@pytest.mark.asyncio
async def test_engine_shutdown_is_idempotent_and_respects_ownership(monkeypatch):
    from akshare_mcp.services.incubation_factory import paper_runtime
    from unittest.mock import Mock

    engines = [SimpleNamespace(start=Mock(), shutdown=AsyncMock()) for _ in range(2)]
    for key, hook, engine in zip(("MATCHING_ENGINE_ENABLED", "NAV_ENGINE_ENABLED"),
                                 ("matching_engine", "nav_engine"), engines, strict=True):
        monkeypatch.setenv(key, "1")
        monkeypatch.setattr(paper_runtime, hook, lambda current=engine: current)
    for dry_run, owns in ((False, False), (True, True), (False, True)):
        provider = build_incubation_support(dry_run=dry_run, owns_paper_trading=owns)
        await provider.start_paper_runtime()
        await provider.start_paper_runtime()
        await provider.stop_paper_runtime()
        await provider.stop_paper_runtime()
    for engine in engines:
        engine.start.assert_called_once_with()
        engine.shutdown.assert_awaited_once_with(grace_sec=2.0)


@pytest.mark.asyncio
async def test_old_positional_only_backfill_hook_receives_one_call(monkeypatch):
    monkeypatch.setenv("INCUBATION_FACTORY_EXECUTION_AUDIT_NATIVE_EVIDENCE_BACKFILL_ENABLED", "1")
    writes = []

    async def backfill(sid, /):
        writes.append(sid)
        return {"saved_signal_count": 1, "saved_row_count": 1}

    db = SimpleNamespace(
        backfill_strategy_signal_evidence_native=backfill,
        list_strategy_paper_trades=AsyncMock(return_value=[{"id": 1}]),
        list_strategy_signal_evidence=AsyncMock(return_value=[]),
    )
    result = await IncubationFactoryRunner()._run_native_execution_evidence_backfill(db, strategies=[{"id": "s1"}])
    assert writes == ["s1"]
    assert result["status"] == "ok" and result["saved_row_count"] == 1


@pytest.mark.asyncio
async def test_default_host_dry_run_uses_the_explicit_store_and_leaves_the_ledger_unchanged(tmp_path, monkeypatch):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema
    from strategy_factory.contracts.dependencies import RuntimeProviders

    register_factory_schema()
    db = SQLiteAdapter(path=tmp_path / "incubation_read_only.sqlite3")
    await db.initialize()
    try:
        await db.save_strategy({"id": "read-only", "name": "audit", "strategy_type": "momentum",
                                "status": "incubating", "params": {}})
        marker = db.connection.total_changes
        monkeypatch.setattr("akshare_mcp.storage.get_db", lambda: pytest.fail("unexpected global store access"))
        provider = RuntimeProviders(
            db_provider=lambda: db,
            incubation_runtime_support_factory=build_incubation_support,
        )
        runtime = build_incubation_runtime(providers=provider, dry_run=True)
        result = await runtime.run_once(dry_run=False)
        assert result["status"] == "completed", result["phase_failures"]
        assert result["dry_run"] and result["strategies_verified"] == 1
        assert result["verification"]["metrics_recorded"] == 0
        assert result["settlement"]["evaluated"] == 0
        assert db.connection.total_changes == marker
        assert db.connection.execute("SELECT COUNT(*) FROM strategy_incubation_metrics").fetchone()[0] == 0
        assert db.connection.execute("SELECT COUNT(*) FROM strategy_domain_events").fetchone()[0] == 0
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_partial_backlog_preserves_acknowledged_counts_and_unconfirmed_writes(monkeypatch):
    monkeypatch.setenv("INCUBATION_FACTORY_PAPER_EXECUTION_BACKLOG_ENABLED", "1")
    service = SimpleNamespace(process_strategies=AsyncMock(side_effect=[
        {"orders_created": 3, "orders_filled": 0, "rejected_orders": 0, "metrics_recorded": 1,
         "items": [{"strategy_id": "s2"}]},
        TimeoutError("after commit"),
    ]))
    monkeypatch.setattr("akshare_mcp.services.incubation.get_strategy_incubation_service", lambda: service)

    async def get_signals(sid, **_kwargs):
        return [{"signal": 1, "signal_date": "2026-10-21" if sid == "s1" else "2026-10-22"}]

    db = SimpleNamespace(get_signals=get_signals, list_strategy_paper_orders=AsyncMock(return_value=[]))
    result = await IncubationFactoryRunner()._run_signal_only_paper_execution_backlog(
        db, strategies=[{"id": "s1"}, {"id": "s2"}],
    )
    assert result["status"] == "partial"
    assert result["orders_created"] is None
    assert result["orders_created_confirmed"] == 3
    assert result["orders_filled"] is None and result["orders_filled_confirmed"] == 0
    assert result["metrics_recorded"] is None and result["metrics_recorded_confirmed"] == 1


@pytest.mark.asyncio
async def test_partial_execution_audit_identifies_unknown_backfill_totals(monkeypatch):
    monkeypatch.setenv("INCUBATION_FACTORY_EXECUTION_AUDIT_ACCEPTANCE_ENABLED", "1")
    monkeypatch.setenv("INCUBATION_FACTORY_EXECUTION_AUDIT_ACCEPTANCE_BACKFILL_ENABLED", "1")
    acceptance = AsyncMock(side_effect=[
        {"status": "ready", "execution_audit_gate_status": "passed",
         "backfill_result": {"native_signal_evidence": {"saved_signal_count": 5}}},
        RuntimeError("acknowledgement unavailable"),
    ])
    result = await IncubationFactoryRunner()._run_execution_audit_acceptance(
        SimpleNamespace(run_execution_audit_acceptance=acceptance),
        strategies=[{"id": "good"}, {"id": "pending"}],
    )
    assert result["status"] == "partial" and result["evaluated"] == 1
    assert result["saved_signal_evidence_count"] is None
    assert result["saved_signal_evidence_count_confirmed"] == 5
    assert result["saved_signal_evidence_count_reason"]


@pytest.mark.asyncio
async def test_diagnostic_only_signal_does_not_implicitly_create_an_account_or_order(monkeypatch):
    sync = AsyncMock(side_effect=AssertionError("diagnostic observations are research only"))
    monkeypatch.setattr("akshare_mcp.services.incubation.get_strategy_incubation_service",
                        lambda: SimpleNamespace(sync_signals_to_orders=sync))
    provider = build_incubation_support()
    result = await provider.generate_signals(object(), {"id": "d", "_intake_stage": "diagnostic"})
    assert result["orders_created"] == result["signals_generated"] == 0
    assert result["reason"] == "diagnostic_observation_only"
    sync.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup_failure", [False, True])
async def test_exit_signal_uses_real_position_keys_and_reports_failed_lookup(monkeypatch, tmp_path, lookup_failure):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from akshare_mcp.config import _strategy_factory_toggles as toggles
    from akshare_mcp.services import incubation

    from strategy_factory.api.runtime import register_factory_schema

    register_factory_schema()
    db = SQLiteAdapter(path=tmp_path / "exit_signal.sqlite3")
    await db.initialize()
    try:
        async with db.acquire() as conn:
            await conn.execute("""INSERT INTO strategy_signals(strategy_id,signal_date,code,signal)
                VALUES ('s1','2026-12-21','000001',-1)""")
            await conn.execute("""INSERT INTO strategy_trade_positions(position_id,strategy_id,account_id,code,status,opened_at)
                VALUES ('p1','s1','a1','000001','open','2026-12-18')""")
        close = AsyncMock(return_value={"orders_created": 1, "positions_closed": 1, "orders_filled": 1})
        monkeypatch.setattr(toggles, "paper_execution_backlog_enabled", lambda: True)
        monkeypatch.setattr(
            incubation, "get_strategy_incubation_service", lambda: SimpleNamespace(force_close_open_positions=close)
        )
        if lookup_failure:
            async with db.acquire() as conn:
                await conn.execute("ALTER TABLE strategy_trade_positions RENAME TO positions_in_migration")
        result = await IncubationFactoryRunner()._run_exit_signal_paper_execution(
            db, strategies=[{"id": "s1"}, {"id": "s1"}], as_of=date(2026, 12, 21)
        )
        if lookup_failure:
            assert result["status"] == "error"
            assert result["reason"] == "candidate_selection_failed"
            assert "strategy_trade_positions" in result["error"]
            close.assert_not_awaited()
        else:
            assert result["status"] == "ok", result
            assert result["exit_orders_created"] == 1
            close.assert_awaited_once()
            assert close.await_args.kwargs["codes"] == ["000001"]
            assert close.await_args.args[1]["_open_positions"] == [{"id": "p1", "code": "000001"}]
    finally:
        await db.close()
