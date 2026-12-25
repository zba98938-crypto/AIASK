"""Stage behavior with isolated per-run state, no scheduler or external services."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest


def _context(**options):
    from strategy_factory.application.cycle_runner import FactoryRunContext

    return FactoryRunContext(
        db=object(), factory_pkg=object(), runtime_adapters=None, trace_id="t", run_id="r",
        start=datetime(2026, 5, 20, tzinfo=timezone.utc), **options,
    )


@pytest.mark.asyncio
async def test_cycle_snapshot_carries_scope_feedback_and_cancellation_checkpoints():
    from strategy_factory.application.cycle.snapshot import collect_snapshot, warmup

    context = _context(read_only=True, target_codes=[" 600519 ", "", "002415"], family_gate_feedback={"a": 3})
    state = context.begin_cycle()
    calls = []

    class Collector:
        async def collect(self, db, *, read_only):
            calls.append(("collect", db, read_only))
            return {"date": "2026-05-20", "degraded": True}

    await warmup(state, None)
    await collect_snapshot(state, lambda pkg: Collector(), lambda: calls.append("check"))
    assert calls == ["check", ("collect", context.db, True), "check"]
    assert state.results["stages"]["warmup"]["reason"] == "read_only"
    assert state.results["stages"]["collect"]["status"] == "partial"
    assert state.snapshot["family_gate_feedback"] == {"a": 3}
    assert state.snapshot["requested_target_codes"] == ["600519", "002415"]
    assert state.results["snapshot_summary"]["target_scope"] == {
        "mode": "explicit", "source": "factory_run_context", "codes": ["600519", "002415"], "count": 2,
    }
    state.snapshot["target_codes"].clear()
    assert state.snapshot["candidate_codes"] == ["600519", "002415"]
    assert context.begin_cycle().results["stages"] == {}


@pytest.mark.asyncio
async def test_cycle_warmup_surfaces_structured_failure_and_never_wraps_cancellation():
    from strategy_factory.application.cycle.snapshot import warmup

    async def degraded():
        return {
            "ok": True, "failed": 1,
            "schedules": [{"task_type": "factor", "task": {"status": "failed", "error_message": "timeout"}}],
        }

    async def cancelled():
        raise asyncio.CancelledError("shutdown")

    context = _context()
    state = context.begin_cycle()
    await warmup(state, degraded)
    assert state.results["stages"]["warmup"]["status"] == "partial"
    assert state.results["summary"]["sync_task_failed_count"] == 1
    assert state.results["summary"]["warmup_error_topn"][0]["error_kind"] == "timeout"
    with pytest.raises(asyncio.CancelledError, match="shutdown"):
        await warmup(context.begin_cycle(), cancelled)


@pytest.mark.asyncio
async def test_cycle_factor_refresh_timeout_is_degraded_but_hard_failure_blocks_only_once():
    from strategy_factory.application.cycle.research import run_factor_research
    from strategy_factory.application.cycle.readiness import assess_readiness

    async def timed_out(gateway, db, snapshot):
        return {"summary": {"refresh_attempted": True, "refresh_status": "timeout", "active_factor_count": 2}}

    async def failed(gateway, db, snapshot):
        raise LookupError("factors missing")

    state = _context().begin_cycle()
    await run_factor_research(state, object(), timed_out)
    assert state.results["stages"]["factor_research"]["status"] == "partial"
    assert state.results["stages"]["factor_research"]["active_factor_count"] == 2
    await run_factor_research(state, object(), failed)
    reason = "factor_research_hard_failure"
    readiness = assess_readiness(state, lambda *_: {"can_proceed": True, "blockers": [reason]})
    assert readiness["can_proceed"] is False
    assert readiness["blockers"] == readiness["critical_blockers"] == [reason]
    assert state.snapshot["factor_research"]["source_chain"] == ["factor_research_error"]
    assert state.snapshot["factory_readiness"]["blocking_stage"] == "factor_research"
    assert state.results["stages"]["readiness"]["status"] == "failed"


def test_cycle_governance_summary_preserves_larger_counts_from_both_sources_and_evidence():
    from strategy_factory.application.cycle.planes import apply_governance_plane_summary

    original = {"refresh_existing_count": 9, "spawn_revision_from_existing_count": 1}
    summary = apply_governance_plane_summary(original, {
        "dedup_artifact": {
            "refreshed_existing_count": 4,
            "refresh_mode_counts": {"spawn_revision_from_existing": 3},
        },
        "submission_artifact": {"raw_validation_total_score_p90": "0.84", "cohort_effective_trials": 2.12648},
        "evidence_artifact": {"multiple_testing_registry_count": 11},
    })
    assert summary["refresh_existing_count"] == 9
    assert summary["governance_refresh_existing_count"] == 4
    assert summary["spawn_revision_from_existing_count"] == 3
    assert summary["raw_validation_total_score_p90"] == 0.84
    assert summary["cohort_effective_trials"] == 2.1265
    assert summary["governance_multiple_testing_registry_count"] == 11
    assert original == {"refresh_existing_count": 9, "spawn_revision_from_existing_count": 1}
