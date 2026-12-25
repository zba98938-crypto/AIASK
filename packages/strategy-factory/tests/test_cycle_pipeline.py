from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace


class CompleteRepository:
    def __getattr__(self, name):
        from strategy_factory.application.runtime_boundary import REQUIRED_REPOSITORY_METHODS

        if name not in REQUIRED_REPOSITORY_METHODS:
            raise AttributeError(name)

        async def _method(*_args, **_kwargs):
            return []

        return _method


def _dependencies():
    from strategy_factory.application.cycle_runner import FactoryCycleDependencies
    from strategy_factory.application.research.runner import ResearchServices
    from strategy_factory.application.services.candidate_pipeline import CandidateServices

    return FactoryCycleDependencies(
        now=lambda: datetime(2026, 5, 20, 12, 0, tzinfo=timezone.utc),
        collector=lambda pkg: pkg.DataCollector(),
        factor_gateway=object(),
        research=ResearchServices(),
        candidates=CandidateServices(deduplicator=lambda pkg: pkg.Deduplicator(), submitter=lambda pkg: pkg.StrategySubmitter()),
    )


def _runtime_adapters(db):
    return SimpleNamespace(
        repository=SimpleNamespace(raw=db),
        vector_search=object(),
        autonomy=object(),
        factor_research=object(),
        incubation=object(),
        validation=object(),
        risk=object(),
    )


def test_cycle_runner_delegates_through_explicit_pipeline():
    from strategy_factory.application.cycle_pipeline import (
        CYCLE_PIPELINE_STAGE_ALIASES,
        CYCLE_PIPELINE_STAGE_ORDER,
    )
    from strategy_factory.application.cycle_runner import (
        FactoryCycleOutcome,
        FactoryCycleRunner,
        FactoryRunContext,
    )

    db = CompleteRepository()
    context = FactoryRunContext(
        db=db,
        factory_pkg=SimpleNamespace(),
        runtime_adapters=_runtime_adapters(db),
        start=datetime(2026, 5, 20, 11, 59, tzinfo=timezone.utc),
        trace_id="trace-1",
        run_id="run-1",
    )
    runner = FactoryCycleRunner(_dependencies(), context)

    async def fake_stages():
        return FactoryCycleOutcome(
            {
                "run_id": context.run_id,
                "trace_id": context.trace_id,
                "status": "success",
                "summary": {},
                "stages": {},
            },
            [],
        )

    runner._run_stages = fake_stages

    import asyncio

    outcome = asyncio.run(runner.run())

    assert outcome.result["cycle_pipeline"]["stage_order"] == list(CYCLE_PIPELINE_STAGE_ORDER)
    assert outcome.result["cycle_pipeline"]["stage_aliases"] == {
        key: list(value) for key, value in CYCLE_PIPELINE_STAGE_ALIASES.items()
    }
    assert [
        item["name"] for item in outcome.result["cycle_pipeline"]["stage_results"]
    ] == list(CYCLE_PIPELINE_STAGE_ORDER)
    assert outcome.result["summary"]["cycle_pipeline_stage_order"] == list(CYCLE_PIPELINE_STAGE_ORDER)
    assert outcome.result["summary"]["cycle_pipeline_stage_aliases"] == {
        key: list(value) for key, value in CYCLE_PIPELINE_STAGE_ALIASES.items()
    }
    assert "candidate_governance" not in outcome.result["summary"]["cycle_pipeline_stage_order"]


def test_cycle_pipeline_returns_runtime_boundary_stage_on_missing_contract():
    from strategy_factory.application.cycle_runner import FactoryCycleRunner, FactoryRunContext

    context = FactoryRunContext(
        db=object(),
        factory_pkg=SimpleNamespace(),
        runtime_adapters=None,
        start=datetime(2026, 5, 20, 11, 59, tzinfo=timezone.utc),
        trace_id="trace-2",
        run_id="run-2",
    )
    runner = FactoryCycleRunner(_dependencies(), context)

    import asyncio

    outcome = asyncio.run(runner.run())

    result = outcome.result
    assert result["status"] == "failed"
    assert "runtime_boundary_failed" in result["stages"]
    assert result["runtime_boundary"]["status"] == "runtime_boundary_failed"
    for key in ("summary", "stages", "quality_gate", "backtest_report", "submit_result", "artifact_refs"):
        assert key in result


def test_cycle_pipeline_reports_each_runner_stage_under_its_own_name():
    from strategy_factory.application.cycle_runner import (
        FactoryCycleOutcome,
        FactoryCycleRunner,
        FactoryRunContext,
    )

    db = CompleteRepository()
    context = FactoryRunContext(
        db=db,
        factory_pkg=SimpleNamespace(),
        runtime_adapters=_runtime_adapters(db),
        start=datetime(2026, 5, 20, 11, 59, tzinfo=timezone.utc),
        trace_id="trace-3",
        run_id="run-3",
    )
    runner = FactoryCycleRunner(_dependencies(), context)

    async def fake_stages():
        return FactoryCycleOutcome(
            {
                "run_id": context.run_id,
                "trace_id": context.trace_id,
                "status": "success",
                "summary": {},
                "stages": {
                    "spawn": {"status": "completed"},
                    "autonomy": {"status": "partial"},
                    "quality_gate": {"status": "completed"},
                    "backtest": {"status": "completed"},
                    "deduplicate": {"status": "completed"},
                    "submit": {"status": "completed"},
                },
            },
            [],
        )

    runner._run_stages = fake_stages

    import asyncio

    outcome = asyncio.run(runner.run())
    canonical = {
        item["name"]: item
        for item in outcome.result["cycle_pipeline"]["stage_results"]
    }

    # Each pipeline stage now reports under the name the runner actually emits,
    # so a stage's status maps straight through instead of being folded into a
    # coarser label. A partial leg stays visible as that leg.
    assert canonical["autonomy"]["status"] == "partial"
    assert canonical["autonomy"]["observed_stage_names"] == ["autonomy"]
    assert canonical["spawn"]["status"] == "completed"
    assert canonical["spawn"]["observed_stage_names"] == ["spawn"]
    assert "candidate_governance" not in canonical
    for stage in ("quality_gate", "backtest", "deduplicate", "submit"):
        assert canonical[stage]["status"] == "completed"
        assert canonical[stage]["observed_stage_names"] == [stage]


def _cycle_with_research(monkeypatch, *, factor_error=None, save_error=None, runtime_enabled=True):
    """Use the real preflight, stage runner, artifact builders and audit with in-memory inputs."""
    from dataclasses import replace

    from strategy_factory.application import cycle_runner as cycle

    events = []

    class Repository(CompleteRepository):
        async def save_daily_snapshot(self, day, snapshot):
            events.append(("save", day, snapshot["factory_readiness"]["can_proceed"]))
            if save_error:
                raise save_error

    class Collector:
        async def collect(self, db):
            events.append("collect")
            return {"date": "2026-05-20", "fg_level": "neutral"}

    class Readiness:
        def evaluate(self, snapshot, research):
            events.append(("readiness", research.get("degraded", False)))
            if factor_error:
                # A permissive readiness service cannot overrule a failed research stage.
                return {"can_proceed": True, "blockers": ["secondary"], "warnings": ["stale"]}
            return {
                "can_proceed": False,
                "blockers": ["insufficient_data"],
                "skip_reason": "insufficient_data",
            }

    async def factor(gateway, db, snapshot):
        events.append("research")
        if factor_error:
            raise factor_error
        return {"summary": {"active_factor_count": 2}}

    async def unexpected_generation(db, snapshot):
        events.append("generation")
        raise AssertionError("generation after readiness rejection")

    db = Repository()
    context = cycle.FactoryRunContext(
        db=db, factory_pkg=SimpleNamespace(DataCollector=Collector), runtime_adapters=_runtime_adapters(db),
        start=datetime(2026, 5, 20, 11, 59, tzinfo=timezone.utc), trace_id="trace", run_id="run",
    )
    runner = cycle.FactoryCycleRunner(replace(_dependencies(), readiness=Readiness()), context)
    monkeypatch.setattr(cycle, "is_factory_runtime_enabled", lambda: runtime_enabled)
    monkeypatch.setattr(runner, "_build_factor_research_artifact", factor)
    monkeypatch.setattr(runner._research_runner, "run_generation", unexpected_generation)
    return runner, events


def test_cycle_readiness_denial_persists_audit_without_generation_or_submission(monkeypatch):
    import asyncio

    runner, events = _cycle_with_research(monkeypatch, save_error=OSError("snapshot full"))
    outcome = asyncio.run(runner.run())
    result = outcome.result
    assert events == ["collect", "research", ("readiness", False), ("save", "2026-05-20", False)]
    assert list(result["stages"]) == ["warmup", "collect", "factor_research", "readiness"]
    assert result["status"] == "skipped"
    assert result["summary"]["skip_reason"] == "insufficient_data"
    assert result["summary"]["elapsed_seconds"] == 60.0
    assert result["summary"]["factory_readiness_can_proceed"] is False
    assert result["stages"]["factor_research"]["active_factor_count"] == 2
    assert result["stages"]["readiness"]["status"] == "failed"
    assert outcome.persistence_failures == [{
        "operation": "save_daily_snapshot", "stage": "collect", "error_type": "OSError", "error": "snapshot full",
    }]
    assert result["summary"]["persistence_failures"] == outcome.persistence_failures
    assert result["summary"]["governance_plane_contract_version"] == result["governance_plane"]["contract_version"]
    assert result["summary"]["research_plane_contract_version"] == result["research_plane"]["contract_version"]
    assert "candidate_recording" not in result
    assert "submit_result" not in result


def test_cycle_research_error_overrides_permissive_readiness(monkeypatch):
    import asyncio

    runner, events = _cycle_with_research(monkeypatch, factor_error=TimeoutError("research unavailable"))
    result = asyncio.run(runner.run()).result
    assert events == ["collect", "research", ("readiness", True), ("save", "2026-05-20", False)]
    assert result["status"] == "skipped"
    assert result["stages"]["factor_research"]["error"] == "research unavailable"
    assert result["stages"]["factor_research"]["hard_failure"] is True
    readiness = result["stages"]["readiness"]
    assert readiness["hard_gate"] is True
    assert readiness["blocking_stage"] == "factor_research"
    assert readiness["blockers"] == ["secondary", "factor_research_hard_failure"]
    assert readiness["critical_blockers"] == ["factor_research_hard_failure"]
    assert readiness["warning_reason_codes"] == ["stale"]
    assert result["summary"]["skip_reason"] == "factor_research_hard_failure"


def test_cycle_research_cancellation_propagates_before_readiness_and_persistence(monkeypatch):
    import asyncio
    import pytest

    runner, events = _cycle_with_research(monkeypatch, factor_error=asyncio.CancelledError("stop"))
    with pytest.raises(asyncio.CancelledError, match="stop"):
        asyncio.run(runner.run())
    assert events == ["collect", "research"]


def test_cycle_runtime_disabled_stops_before_collection_and_audits_skip(monkeypatch):
    import asyncio

    runner, events = _cycle_with_research(monkeypatch, runtime_enabled=False)
    result = asyncio.run(runner.run()).result
    assert events == []
    assert result["status"] == "skipped" and result["elapsed_seconds"] == 0.0
    assert result["summary"]["factory_readiness_blocking_reason_codes"] == ["runtime_disabled"]
    assert result["stages"]["readiness"]["status"] == "skipped"
    assert result["stages"]["readiness"]["authority"]["blocked"] is True
    assert result["summary"]["governance_plane_contract_version"] == result["governance_plane"]["contract_version"]
