"""Verify real stage write paths, replay boundaries and failure accounting without live services."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.asyncio
async def test_real_collector_suppresses_refresh_and_snapshot_write_only_in_read_only_mode(monkeypatch):
    from strategy_factory.application import collect

    engine = SimpleNamespace(refresh=AsyncMock(return_value={}))
    package = SimpleNamespace(get_local_event_engine=lambda: engine)
    monkeypatch.setattr(collect, "get_strategy_factory_package", lambda: package)
    monkeypatch.setattr(collect, "resolve_event_runtime_mode", lambda: "refresh")
    monkeypatch.setattr(
        collect,
        "resolve_session_date",
        AsyncMock(
            return_value={
                "source": collect.SESSION_SOURCE_SYNCED,
                "date": date(2026, 10, 30),
            }
        ),
    )
    collector = collect.DataCollector(
        sentiment_analyzer_factory=lambda: SimpleNamespace(
            calculate_fear_greed_index=lambda *_: {"index": 44, "level": "neutral"},
        )
    )
    db = SimpleNamespace(
        get_klines=AsyncMock(return_value=[{"close": 90}]),
        get_limit_up_stats=AsyncMock(return_value={}),
        get_factor_ic_history=AsyncMock(return_value=[]),
        count_strategies_by_type=AsyncMock(return_value={}),
        save_daily_snapshot=AsyncMock(),
        list_strategies=AsyncMock(return_value=[]),
    )
    shadow = await collector.collect(db, read_only=True)
    assert shadow["event_runtime"]["read_only"] is True and shadow["event_runtime"]["refresh_attempted"] is False
    assert shadow["prediction_as_of"] == "2026-10-30" and shadow["fear_greed_index"] == 44
    engine.refresh.assert_not_called()
    db.save_daily_snapshot.assert_not_called()
    primary = await collector.collect(db)
    assert primary["event_runtime"]["refresh_attempted"] is True
    engine.refresh.assert_awaited_once()
    db.save_daily_snapshot.assert_awaited_once()


@pytest.mark.asyncio
async def test_real_elimination_computes_same_decisions_without_status_or_log_writes(monkeypatch):
    from strategy_factory.application import elimination

    status = AsyncMock()
    monkeypatch.setattr(elimination, "_update_strategy_status", status)
    db = SimpleNamespace(
        list_strategies=AsyncMock(return_value=[{"id": "bad"}, {"id": "watch"}]),
        get_strategy_metrics=AsyncMock(
            side_effect=lambda sid: [
                {
                    "period": "all",
                    "max_drawdown": 0.45 if sid == "bad" else 0.1,
                    "sharpe_ratio": -0.25,
                    "win_rate": 0.5,
                    "trade_count": 60,
                }
            ]
        ),
        save_elimination_log=AsyncMock(),
    )
    checker = elimination.EliminationChecker()
    shadow = await checker.check(db, read_only=True)
    assert [item["action"] for item in shadow] == ["deprecated", "probation"]
    status.assert_not_called()
    db.save_elimination_log.assert_not_called()
    assert await checker.check(db) == shadow
    assert status.await_count == 2
    db.save_elimination_log.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,explicit", [("stock_first_observe_primary", True), ("stock_first_observe_shadow", False)]
)
async def test_read_only_context_disables_research_refresh_and_warmup_even_if_host_config_allows_writes(
    monkeypatch, mode, explicit
):
    from strategy_factory.application import cycle_runner as cycle
    from strategy_factory.application.research import runner as research
    from strategy_factory.application.runtime_boundary import REQUIRED_RUNTIME_ADAPTERS, REQUIRED_REPOSITORY_METHODS
    from strategy_factory.application.services.candidate_pipeline import CandidateServices

    moment = datetime(2026, 12, 21, 16, tzinfo=timezone.utc)
    db = SimpleNamespace(**{key: AsyncMock(return_value=[]) for key in REQUIRED_REPOSITORY_METHODS})
    runtime = SimpleNamespace(**{key: object() for key in REQUIRED_RUNTIME_ADAPTERS})
    runtime.repository = SimpleNamespace(raw=db)
    warmup = AsyncMock(return_value={"status": "ready"})
    gateway = SimpleNamespace(
        build_artifact=AsyncMock(return_value={"summary": {"active_factor_count": 1}}),
        refresh=AsyncMock(return_value={"ok": True}),
    )
    monkeypatch.setattr(research, "resolve_factor_refresh_trigger", lambda *args, **kwargs: "stale_artifact")
    monkeypatch.setattr(research, "is_factory_factor_auto_refresh_enabled", lambda: True)
    monkeypatch.setattr(cycle, "is_factory_runtime_enabled", lambda: True)
    monkeypatch.setenv("STRATEGY_FACTORY_FACTOR_REFRESH_SELF_HEAL", "1")
    db.save_daily_snapshot = AsyncMock()
    board = Mock()
    collector = SimpleNamespace(collect=AsyncMock(return_value={"date": "2026-12-21", "fg_level": "neutral"}))
    submitter = SimpleNamespace(submit=AsyncMock(return_value={"submitted": 0}))
    eliminator = SimpleNamespace(check=AsyncMock(return_value=[]))
    pkg = SimpleNamespace(BacktestFilter=lambda: SimpleNamespace(), EliminationChecker=lambda: eliminator)
    context = cycle.FactoryRunContext(
        db=db,
        factory_pkg=pkg,
        runtime_adapters=runtime,
        start=moment,
        trace_id="trace",
        run_id="read-only",
        execution_mode=mode,
        read_only=explicit,
    )
    # Deliberately pass host defaults for a primary run. Read-only is a per-call restriction.
    services = cycle.FactoryCycleDependencies(
        now=lambda: moment,
        collector=lambda pkg: collector,
        warmup=warmup,
        factor_gateway=gateway,
        candidates=CandidateServices(
            deduplicator=lambda pkg: SimpleNamespace(), submitter=lambda pkg: submitter, task_board=board
        ),
        research=research.ResearchServices(),
    )
    runner = cycle.FactoryCycleRunner(services, context)
    monkeypatch.setattr(runner, "_build_factory_readiness", lambda *_: {"can_proceed": True})
    monkeypatch.setattr(
        runner._research_runner, "run_generation", AsyncMock(return_value=research.ResearchGenerationResult())
    )
    result = (await runner.run()).result
    assert result.get("error") is None, result
    assert result["stages"]["warmup"]["status"] == "skipped"
    collector.collect.assert_awaited_once_with(db, read_only=True)
    gateway.refresh.assert_not_called()
    gateway.build_artifact.assert_awaited_once()
    eliminator.check.assert_awaited_once_with(db, "neutral", read_only=True)
    warmup.assert_not_called()
    submitter.submit.assert_awaited_once()
    assert submitter.submit.await_args.kwargs == {"read_only": True}
    assert not board.mock_calls
    assert not [key for key, method in vars(db).items() if method.await_count]
    assert result["summary"]["read_only"] is True


@pytest.mark.asyncio
async def test_cancelled_evidence_stage_blocks_lease_before_propagating_cancellation():
    from strategy_factory.application.services.candidate_pipeline import CandidatePipeline, CandidateServices

    board = Mock()
    board.create_task.return_value = {"task_id": "t"}
    board.claim_task.return_value = {"task_id": "t", "claim_token": "owned"}
    scoring = SimpleNamespace(filter=AsyncMock(side_effect=asyncio.CancelledError()))
    submitter = SimpleNamespace(submit=AsyncMock())
    pipeline = CandidatePipeline(
        SimpleNamespace(BacktestFilter=lambda: scoring),
        CandidateServices(deduplicator=lambda pkg: object(), submitter=lambda pkg: submitter, task_board=board),
    )
    with pytest.raises(asyncio.CancelledError):
        await pipeline.run([{"candidate_id": "one"}], {}, object())
    board.block_task.assert_called_once_with("t", "candidate pipeline cancelled", claim_token="owned")
    board.complete_task.assert_not_called()
    submitter.submit.assert_not_called()


@pytest.mark.asyncio
async def test_canonical_run_rejects_incomplete_runtime_before_accessing_factory_stages():
    from strategy_factory.application.factory_scheduler import StrategyFactoryScheduler

    db = SimpleNamespace(save_strategy_factory_run=AsyncMock())
    scheduler = StrategyFactoryScheduler(db_provider=lambda: db)
    result, failures = await scheduler._execute_factory_cycle_once(
        db,
        previous_result=None,
        execution_mode="v2_primary",
        read_only=True,
    )
    assert result["status"] == "failed" and result["runtime_boundary"]["status"] == "runtime_boundary_failed"
    assert result["runtime_boundary"]["missing_runtime_adapters"]
    assert not failures
    db.save_strategy_factory_run.assert_not_called()
    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_standalone_stock_shadow_skips_paper_board_and_persistence(monkeypatch):
    from strategy_factory.application.factory_scheduler import StrategyFactoryScheduler
    from strategy_factory.application.scheduling import modes
    from strategy_factory.application.research import paper_trading_scheduler

    db = SimpleNamespace(
        save_strategy_factory_run=AsyncMock(),
        save_scheduler_state=AsyncMock(),
        save_strategy_factory_run_artifact=AsyncMock(),
        load_scheduler_state=AsyncMock(return_value={}),
    )
    scheduler = StrategyFactoryScheduler(db_provider=lambda: db)
    previous = {"run_id": "prior", "status": "success", "summary": {"submitted": 5}}
    scheduler.last_result = previous
    runner = AsyncMock(return_value=({"status": "success_observe_only", "run_id": "shadow", "summary": {}}, []))
    monkeypatch.setattr(scheduler, "_execute_factory_cycle_once", runner)
    monkeypatch.setattr(modes, "_gate3_record_only_enabled", lambda: False)
    paper = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(paper_trading_scheduler, "run_paper_trading_cycle", paper)
    board = Mock()
    board.create_task.return_value = {"task_id": "t"}
    board.claim_task.return_value = {"task_id": "t", "claim_token": "owned"}
    scheduler._task_board = board
    result = await scheduler.run_once(execution_mode="stock_first_observe_shadow", target_codes=["600000"])
    assert result["status"] == "success_observe_only"
    assert result["paper_trading_cycle"]["reason"] == "shadow_readonly"
    assert runner.await_count == 1
    kwargs = runner.await_args.kwargs
    assert kwargs["parity_role"] == "shadow" and kwargs["read_only"] is True
    assert kwargs["target_codes"] == ["600000"]
    assert not board.mock_calls
    paper.assert_not_called()
    assert scheduler.last_result is previous and scheduler.status()["cycle_count"] == 0
    db.save_strategy_factory_run.assert_not_called()
    db.save_strategy_factory_run_artifact.assert_not_called()
    db.save_scheduler_state.assert_not_called()
    await scheduler.shutdown()
