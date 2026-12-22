"""Budget allocation, bounded parallel candidate handling and result aggregation."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from typing import List, Optional

from ...domain.constants import SUBMIT_CONCURRENCY
from ..incubation_budgeter import IncubationBudgeter
from ..quality_gates import build_completed_gate_3_report
from .coordinator import SubmissionCoordinator

logger = logging.getLogger(__name__)


async def submit_batch(
    coordinator: SubmissionCoordinator,
    candidates: List[dict],
    snapshot: dict,
    *,
    read_only: bool = False,
) -> dict:
    """批量提交候选策略，每个策略独立处理，单个失败不影响其他。"""
    created = 0
    created_total = 0
    created_strategy_pool = 0
    created_audit_only = 0
    refreshed = 0
    submitted = 0
    gate_3_input = 0
    passed = 0
    gate_3_passed = 0
    gate_3_failed = 0
    gate_3_provisional_passed = 0
    gate_3_recorded = 0
    gate3_quality_recorded = 0
    audit_evidence_counts: Counter[str] = Counter()
    gate3_record_quality_qualified_count = 0
    gate3_record_diagnostic_only_count = 0
    gate_3_failure_codes: Counter[str] = Counter()
    submission_lane_counts: Counter[str] = Counter()
    submission_action_type_counts: Counter[str] = Counter()
    admission_decision_counts: Counter[str] = Counter()
    strict_incubation_ready_count = 0
    factor_performance_reported_count = 0
    pre_observe_hard_reject_count = 0
    submitted_items: List[dict] = []
    incubation_budget_plan = IncubationBudgeter.plan(candidates, snapshot)
    incubation_budget_summary = dict(incubation_budget_plan.get("summary") or {})
    for candidate in candidates:
        marker = int(id(candidate))
        existing_budget = dict(candidate.get("incubation_budget") or {})
        planned_budget = dict((incubation_budget_plan.get("plans") or {}).get(marker) or {})
        merged_budget = {**planned_budget, **existing_budget}
        planned_track = str(planned_budget.get("track") or "").strip().lower()
        if planned_track in {
            "formal_incubation",
            "observe_incubation",
            "deferred_budget_queue",
            "deferred_submission",
        }:
            merged_budget["track"] = planned_track
        observe_first_requested = bool(candidate.get("observe_first_intake")) or bool(
            dict(candidate.get("params") or {}).get("observe_first_intake")
        )
        if observe_first_requested:
            # Observe-first candidates still carry a micro observe placeholder from the
            # candidate pipeline, but the budget planner may explicitly reserve a formal
            # slot for a strict-ready sample. Preserve that formal plan here so the
            # downstream admission authority can actually request formal incubation. The
            # planner can also defer a feedback-controlled candidate; do not let the
            # observe-first placeholder re-open that lane.
            if planned_track == "formal_incubation":
                merged_budget["track"] = "formal_incubation"
                if planned_budget.get("budget_tier") not in (None, "", [], {}):
                    merged_budget["budget_tier"] = planned_budget.get("budget_tier")
            elif planned_track in {"deferred_budget_queue", "deferred_submission"}:
                merged_budget["track"] = planned_track
            else:
                merged_budget["track"] = "observe_incubation"
                merged_budget.setdefault("budget_tier", "micro")
            merged_budget["observe_first_intake"] = True
        candidate["incubation_budget"] = merged_budget
    submit_concurrency = int(SUBMIT_CONCURRENCY)
    sem = asyncio.Semaphore(submit_concurrency)

    async def _submit_guarded(candidate: dict) -> Optional[dict]:
        async with sem:
            try:
                return await coordinator.execute(
                    candidate,
                    snapshot,
                    read_only=read_only,
                )
            except Exception as exc:
                logger.warning("StrategySubmitter: failed for %s: %s", candidate.get("strategy_type"), exc)
                return None

    results = await asyncio.gather(
        *[_submit_guarded(c) for c in candidates],
        return_exceptions=True,
    )
    for result in results:
        if result is None or isinstance(result, BaseException):
            continue
        gate_3_input += 1
        if result.get("created_total", result.get("created", False)):
            created_total += 1
        if result.get("created_strategy_pool", result.get("created", False)):
            created += 1
            created_strategy_pool += 1
        if result.get("created_audit_only"):
            created_audit_only += 1
        if result.get("refreshed_existing"):
            refreshed += 1
        if result.get("submitted"):
            submitted += 1
        if result.get("gate_3_recorded"):
            gate_3_recorded += 1
        if result.get("gate3_quality_recorded") or result.get("gate3_record_quality_qualified"):
            gate3_quality_recorded += 1
            gate3_record_quality_qualified_count += 1
        if result.get("gate3_record_diagnostic_only"):
            gate3_record_diagnostic_only_count += 1
        if result.get("passed"):
            passed += 1
        gate_3 = dict(result.get("gate_3") or {})
        gate_a_decision = str(gate_3.get("gate_a_decision") or "").strip().lower()
        gate_a_short_circuit = (
            gate_a_decision in {"revise", "reject"}
            and str(gate_3.get("admission_stage") or "").strip().lower() == "gate_a"
        )
        if gate_3.get("passed"):
            gate_3_passed += 1
            if gate_3.get("provisional_pass"):
                gate_3_provisional_passed += 1
        elif not gate_a_short_circuit:
            gate_3_failed += 1
            for code in gate_3.get("reason_codes") or []:
                normalized = str(code or "").strip()
                if normalized:
                    gate_3_failure_codes[normalized] += 1
        summary = dict(result["summary"] or {})
        if status := summary.get("gate3_audit_evidence_status"):
            audit_evidence_counts[status] += 1
        submission_lane = str(summary.get("submission_lane") or "").strip().lower()
        if submission_lane:
            submission_lane_counts[submission_lane] += 1
        action_type = str(summary.get("submission_action_type") or "").strip().lower()
        if action_type:
            submission_action_type_counts[action_type] += 1
        admission_decision = str(summary.get("admission_decision") or "").strip().lower()
        if admission_decision:
            admission_decision_counts[admission_decision] += 1
        if bool(summary.get("strict_incubation_ready")):
            strict_incubation_ready_count += 1
        if bool(summary.get("factor_performance_reported")):
            factor_performance_reported_count += 1
        if list(summary.get("pre_observe_hard_reject_reasons") or []):
            pre_observe_hard_reject_count += 1
        submitted_items.append(summary)

    planned_track_counts = dict(incubation_budget_summary.get("track_counts") or {})
    effective_track_counts = {
        "formal_incubation": int(submission_lane_counts.get("formal_incubation") or 0),
        "observe_incubation": int(submission_lane_counts.get("observe_incubation") or 0)
        + int(submission_lane_counts.get("diagnostic_observation") or 0),
        "deferred_budget_queue": int(submission_lane_counts.get("deferred_submission") or 0),
    }
    concrete_final_track_total = sum(int(value or 0) for value in effective_track_counts.values())
    final_lane_counts = dict(submission_lane_counts)
    if final_lane_counts:
        reconciled_budget_summary = {
            **incubation_budget_summary,
            "planned_track_counts": planned_track_counts,
            "final_lane_counts": final_lane_counts,
            "effective_track_counts": effective_track_counts,
            "track_counts_reconciled": bool(concrete_final_track_total > 0),
            "auto_promoted_formal_count": max(
                0,
                int(effective_track_counts.get("formal_incubation") or 0)
                - int(planned_track_counts.get("formal_incubation") or 0),
            ),
            "auto_promoted_observe_count": max(
                0,
                int(effective_track_counts.get("observe_incubation") or 0)
                - int(planned_track_counts.get("observe_incubation") or 0),
            ),
        }
        if concrete_final_track_total > 0:
            reconciled_budget_summary["track_counts"] = effective_track_counts
        incubation_budget_summary = reconciled_budget_summary

    observe_admitted_count = int(submission_lane_counts.get("observe_incubation") or 0) + int(
        submission_lane_counts.get("diagnostic_observation") or 0
    )
    gate3_audit_failed_count = gate_3_failed
    gate_report = build_completed_gate_3_report(
        {
            "gate_3_input": gate_3_input,
            "submitted": submitted,
            "gate_3_passed": gate_3_passed,
            "gate_3_failed": gate_3_failed,
            "gate_3_recorded": gate_3_recorded,
            "gate3_quality_recorded": gate3_quality_recorded,
            "gate3_record_quality_qualified_count": gate3_record_quality_qualified_count,
            "gate3_record_diagnostic_only_count": gate3_record_diagnostic_only_count,
            "gate3_audit_failed_count": gate3_audit_failed_count,
            "gate3_audit_evidence_counts": dict(audit_evidence_counts),
            "gate_3_provisional_passed": gate_3_provisional_passed,
            "gate_3_failure_reason_topn": [
                {"reason_code": reason_code, "count": count}
                for reason_code, count in gate_3_failure_codes.most_common(5)
            ],
            "observe_admitted_count": observe_admitted_count,
            "pre_observe_hard_reject_count": pre_observe_hard_reject_count,
            "formal_incubation_count": int(submission_lane_counts.get("formal_incubation") or 0),
            "observe_incubation_count": int(submission_lane_counts.get("observe_incubation") or 0),
            "diagnostic_observation_count": int(submission_lane_counts.get("diagnostic_observation") or 0),
            "live_ready_review_count": int(submission_lane_counts.get("live_ready_review") or 0),
            "deferred_submission_count": int(submission_lane_counts.get("deferred_submission") or 0),
            "research_only_count": int(submission_action_type_counts.get("research_only") or 0),
            "strict_incubation_ready_count": strict_incubation_ready_count,
        }
    )

    summary = {
        "created": created,
        "created_total": created_total,
        "created_strategy_pool": created_strategy_pool,
        "created_audit_only": created_audit_only,
        "refreshed": refreshed,
        "gate_3_input": gate_3_input,
        "submitted": submitted,
        "passed_quality_gate": passed,
        "gate_3_passed": gate_3_passed,
        "gate_3_failed": gate_3_failed,
        "gate_3_recorded": gate_3_recorded,
        "gate3_quality_recorded": gate3_quality_recorded,
        "gate3_record_quality_qualified_count": gate3_record_quality_qualified_count,
        "gate3_record_diagnostic_only_count": gate3_record_diagnostic_only_count,
        "gate3_audit_failed_count": gate3_audit_failed_count,
        "gate3_audit_evidence_counts": dict(audit_evidence_counts),
        "gate_3_provisional_passed": gate_3_provisional_passed,
        "gate_3_failure_reason_topn": gate_report["gate_3"]["failure_reason_topn"],
        "observe_admitted_count": observe_admitted_count,
        "pre_observe_hard_reject_count": pre_observe_hard_reject_count,
        "formal_incubation_count": int(submission_lane_counts.get("formal_incubation") or 0),
        "observe_incubation_count": int(submission_lane_counts.get("observe_incubation") or 0),
        "diagnostic_observation_count": int(submission_lane_counts.get("diagnostic_observation") or 0),
        "live_ready_review_count": int(submission_lane_counts.get("live_ready_review") or 0),
        "deferred_submission_count": int(submission_lane_counts.get("deferred_submission") or 0),
        "research_only_count": int(submission_action_type_counts.get("research_only") or 0),
        "strict_incubation_ready_count": strict_incubation_ready_count,
        "factor_performance_reported_count": factor_performance_reported_count,
        "quality_gate": gate_report,
        "gate_report": gate_report,
        "incubation_budget_summary": incubation_budget_summary,
        "admission_decision_counts": dict(admission_decision_counts),
        "strategies": submitted_items,
    }
    # Drain last so report construction errors leave the entries recoverable.
    persistence_dlq = coordinator.persistence.drain_failures()
    summary["persistence_dlq_count"] = len(persistence_dlq)
    summary["persistence_dlq"] = persistence_dlq
    return summary
