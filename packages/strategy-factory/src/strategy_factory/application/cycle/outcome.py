"""Aggregate run evidence and audit success, failure or early stop."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Callable

from .._cycle_success_summary import build_success_run_summary
from ..factory_market_views import build_research_window_status
from ..run_models import FactoryRunStatus
from ..services.cycle_artifacts import aggregate_vector_submission_metrics, apply_run_audit
from ..services.cycle_audit import (
    aggregate_backtest_audit_metrics, aggregate_submission_audit_metrics, build_layered_run_summary,
)
from .candidates import EvaluatedBatch, GeneratedBatch
from .planes import apply_governance_plane_summary, apply_research_plane_summary
from .state import CycleState

logger = logging.getLogger(__name__)


def _apply_observation_counts(results: dict[str, Any], quality_gate_report: dict[str, Any]) -> None:
    observe_first_summary = dict(quality_gate_report.get("observe_first") or {})
    if observe_first_summary:
        results["summary"].update(
            {
                "observe_first_enabled": bool(observe_first_summary.get("enabled")),
                "observe_first_mode": observe_first_summary.get("mode"),
                "observed_candidate_count": int(
                    observe_first_summary.get("deduped_observe_intake_count")
                    or observe_first_summary.get("observe_intake_count")
                    or 0
                ),
                "pre_observe_hard_reject_count": int(
                    observe_first_summary.get("pre_observe_hard_reject_count") or 0
                ),
                "gate3_pre_observe_block_count": int(
                    observe_first_summary.get("gate3_pre_observe_block_count") or 0
                ),
                "pre_observe_gate_removed": bool(
                    observe_first_summary.get("pre_observe_gate_removed")
                ),
                "legacy_gate_report_mode": observe_first_summary.get(
                    "legacy_gate_report_mode"
                ),
                "legacy_gate_executed": bool(
                    observe_first_summary.get("legacy_gate_executed")
                ),
                "legacy_funnel_executed": bool(
                    observe_first_summary.get("legacy_funnel_executed")
                ),
                "evidence_scoring_mode": (
                    observe_first_summary.get("evidence_scoring_mode")
                    or quality_gate_report.get("evidence_scoring_mode")
                ),
                "stock_first_flow": "observe_first",
            }
        )


def _log_completion(
    results: dict[str, Any],
    elapsed: float,
    generated: GeneratedBatch,
    evaluated: EvaluatedBatch,
    eliminated: list[dict[str, Any]],
) -> None:
    submit_result = results["submit_result"]
    submit_log_summary = {
        "created": submit_result.get("created", 0),
        "created_total": submit_result.get("created_total", 0),
        "created_strategy_pool": submit_result.get("created_strategy_pool", 0),
        "created_audit_only": submit_result.get("created_audit_only", 0),
        "submitted": submit_result.get("submitted", 0),
        "gate_3_input": submit_result.get("gate_3_input", len(evaluated.unique)),
        "gate_3_passed": submit_result.get("gate_3_passed", 0),
        "gate_3_failed": submit_result.get("gate_3_failed", 0),
        "gate_3_recorded": submit_result.get("gate_3_recorded", 0),
        "gate3_quality_recorded": submit_result.get("gate3_quality_recorded", 0),
        "gate3_record_quality_qualified_count": submit_result.get(
            "gate3_record_quality_qualified_count",
            0,
        ),
        "gate3_record_diagnostic_only_count": submit_result.get(
            "gate3_record_diagnostic_only_count",
            0,
        ),
        "gate_3_failure_topn": list(submit_result.get("gate_3_failure_reason_topn") or [])[:5],
        "validation_grade_counts": dict(results["summary"].get("validation_grade_counts") or {}),
        "qualified_validation_grade_counts": dict(
            results["summary"].get("qualified_validation_grade_counts") or {}
        ),
        "diagnostic_validation_grade_counts": dict(
            results["summary"].get("diagnostic_validation_grade_counts") or {}
        ),
    }

    logger.info(
        "StrategyFactory: completed in %.1fs — spawned %d, backtest passed %d, dedup %d, submitted %s, eliminated %d",
        elapsed,
        len(generated.candidates),
        len(evaluated.passed),
        len(evaluated.unique),
        submit_log_summary,
        len(eliminated),
    )


def finish_success(
    state: CycleState,
    generated: GeneratedBatch,
    evaluated: EvaluatedBatch,
    eliminated: list[dict[str, Any]],
    now: Callable[[], datetime],
) -> None:
    results = state.results
    snapshot = state.snapshot
    submit_result = results["submit_result"]
    backtest_report = results["backtest_report"]
    quality_gate_report = results["quality_gate"]
    elapsed = (now() - state.context.start).total_seconds()
    results["status"] = FactoryRunStatus.SUCCESS.value
    results["completed_at"] = now().isoformat()
    results["elapsed_seconds"] = round(elapsed, 1)
    autonomy_summary = results.get("stages", {}).get("autonomy") or {}
    vector_summary = aggregate_vector_submission_metrics(submit_result)
    task_scan_summary = dict((autonomy_summary.get("task_scan") or {}).get("summary") or {})
    task_source_counts = dict(
        autonomy_summary.get("task_source_counts")
        or task_scan_summary.get("task_sources")
        or {}
    )
    bulk_stock_matrix_family_counts = dict(
        task_scan_summary.get("bulk_stock_matrix_family_counts") or {}
    )
    bulk_stock_matrix_allocation_pass_counts = dict(
        task_scan_summary.get("bulk_stock_matrix_allocation_pass_counts") or {}
    )
    factor_research_summary = dict((snapshot.get("factor_research") or {}).get("summary") or {})
    factor_refresh_summary = dict((snapshot.get("factor_research") or {}).get("freshness_repair") or {})
    readiness_summary = dict(results.get("stages", {}).get("readiness") or {})
    warmup_summary = dict(results.get("stages", {}).get("warmup") or {})
    backtest_audit_summary = aggregate_backtest_audit_metrics(backtest_report)
    submission_audit_summary = aggregate_submission_audit_metrics(submit_result)
    results["summary"] = build_success_run_summary(
        trace_id=state.context.trace_id,
        snapshot=snapshot,
        candidates=generated.candidates,
        passed=evaluated.passed,
        unique=evaluated.unique,
        eliminated=eliminated,
        spawn_report=generated.spawn_report,
        submit_result=submit_result,
        quality_gate_report=quality_gate_report,
        backtest_report=backtest_report,
        autonomy_summary=autonomy_summary,
        task_scan_summary=task_scan_summary,
        task_source_counts=task_source_counts,
        bulk_stock_matrix_family_counts=bulk_stock_matrix_family_counts,
        bulk_stock_matrix_allocation_pass_counts=bulk_stock_matrix_allocation_pass_counts,
        factor_research_summary=factor_research_summary,
        factor_refresh_summary=factor_refresh_summary,
        readiness_summary=readiness_summary,
        warmup_summary=warmup_summary,
        backtest_audit_summary=backtest_audit_summary,
        submission_audit_summary=submission_audit_summary,
        vector_summary=vector_summary,
        elapsed=elapsed,
    )
    results["summary"]["tradeability_certification"] = dict(
        results.get("tradeability_certification") or {}
    )
    results["research_window"] = build_research_window_status(results["summary"])
    results["summary"]["research_window"] = dict(results.get("research_window") or {})
    if generated.full_market_topn:
        results["summary"]["full_market_topn"] = generated.full_market_topn
    results["summary"]["spawn_policy_version"] = (
        dict(generated.spawn_report.get("summary") or {}).get("policy_version")
    )
    results["summary"] = apply_research_plane_summary(
        results["summary"],
        results["research_plane"],
    )
    results["summary"] = apply_governance_plane_summary(
        results["summary"],
        results["governance_plane"],
    )
    _apply_observation_counts(results, quality_gate_report)
    results["summary"].update(build_layered_run_summary(results["summary"], submit_result))
    apply_run_audit(results, persistence_failures=state.persistence_failures)
    _log_completion(results, elapsed, generated, evaluated, eliminated)


def finish_skipped(state: CycleState, readiness: dict[str, Any] | None = None) -> None:
    results = state.results
    if readiness is not None:
        results["summary"] = apply_research_plane_summary(results["summary"], results["research_plane"])
    results["summary"] = apply_governance_plane_summary(results["summary"], results["governance_plane"])
    results["summary"].update(build_layered_run_summary(results["summary"], None))
    if readiness is not None:
        logger.warning(
            "StrategyFactory: run %s blocked by readiness controls: %s",
            results.get("run_id"),
            readiness.get("blockers"),
        )
    apply_run_audit(results, persistence_failures=state.persistence_failures)


def finish_failure(state: CycleState, exc: Exception, now: Callable[[], datetime]) -> None:
    results = state.results
    trace_id = state.context.trace_id
    elapsed = (now() - state.context.start).total_seconds()
    logger.error("StrategyFactory: run_once failed: %s", exc, exc_info=True)
    results["status"] = FactoryRunStatus.FAILED.value
    results["completed_at"] = now().isoformat()
    results["elapsed_seconds"] = round(elapsed, 1)
    results["error"] = str(exc)
    results["summary"] = {"trace_id": trace_id, "elapsed_seconds": round(elapsed, 1), "error": str(exc)}
    results["summary"].update(build_layered_run_summary(results["summary"], None))
    apply_run_audit(results, persistence_failures=state.persistence_failures)
