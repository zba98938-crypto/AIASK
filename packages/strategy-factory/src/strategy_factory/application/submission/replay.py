"""Reassess an existing strategy without creating another strategy row."""

from __future__ import annotations

from typing import Any, Optional

from ...contracts.candidate_contract import apply_resolved_candidate_envelope
from ...contracts.submission import SubmissionExecutionOptions
from .._runtime_toggles import (
    strategy_factory_gate3_record_only_enabled as _gate3_record_only_enabled,
)
from ..semantic_contract import (
    audit_candidate_semantic_contract,
    ensure_candidate_semantic_contract,
    synthesize_confidence_contract,
)
from .evidence import _enrich_quality_report_v2
from .lifecycle import SubmissionLifecycle
from .persistence import StrategyUpsertService
from .plan import AdmissionPlan
from .policy import SubmissionPolicy
from .quality import SubmissionQuality
from .recording import ExperimentRecorder
from .semantics import (
    _SEMANTIC_CONTRACT_FIELDS,
    _apply_candidate_semantic_contract,
    _apply_semantic_contract_gate,
    _semantic_contract_feature_enabled,
)


def _build_replay_candidate(
    strategy: dict,
    *,
    latest_report: Optional[dict],
    backtest_metrics: Optional[dict],
) -> dict[str, Any]:
    payload = dict(strategy or {})
    params = dict(payload.get("params") or {})
    report = dict(latest_report or {})
    summary = dict(report.get("summary") or {})
    quality_gate = dict(report.get("quality_gate") or {})
    candidate = apply_resolved_candidate_envelope(
        {
            **payload,
            "id": payload.get("id"),
            "name": payload.get("name"),
            "strategy_type": payload.get("strategy_type"),
            "params": params,
            "spawn_reason": (
                summary.get("spawn_reason") or payload.get("spawn_reason") or params.get("spawn_reason")
            ),
            "dedup_result": dict(
                report.get("dedup_report") or payload.get("dedup_result") or params.get("dedup_result") or {}
            ),
            "committee_review": dict(
                report.get("committee_review")
                or summary.get("committee_review")
                or payload.get("committee_review")
                or params.get("committee_review")
                or {}
            ),
            "backtest_metrics": dict(backtest_metrics or report.get("backtest_metrics") or {}),
        }
    )
    incubation_budget = dict(
        candidate.get("incubation_budget")
        or params.get("incubation_budget")
        or summary.get("incubation_budget")
        or {}
    )
    summary_track = str(summary.get("incubation_budget_track") or "").strip()
    if summary_track and not incubation_budget.get("track"):
        incubation_budget["track"] = summary_track
    if summary.get("incubation_budget_rank") is not None and incubation_budget.get("rank") is None:
        incubation_budget["rank"] = summary.get("incubation_budget_rank")
    if (
        summary.get("incubation_budget_priority_score") is not None
        and incubation_budget.get("priority_score") is None
    ):
        incubation_budget["priority_score"] = summary.get("incubation_budget_priority_score")
    if (
        summary.get("incubation_budget_exploration_candidate") is not None
        and incubation_budget.get("exploration_candidate") is None
    ):
        incubation_budget["exploration_candidate"] = bool(summary.get("incubation_budget_exploration_candidate"))
    if incubation_budget:
        candidate["incubation_budget"] = incubation_budget
    for field_name in _SEMANTIC_CONTRACT_FIELDS:
        value = candidate.get(field_name)
        if value in (None, "", [], {}):
            value = params.get(field_name)
        if value in (None, "", [], {}):
            value = summary.get(field_name)
        if value in (None, "", [], {}):
            value = quality_gate.get(field_name)
        if value not in (None, "", [], {}):
            candidate[field_name] = value
    return AdmissionPlan._ensure_runtime_playbook(candidate)


async def replay(
    strategy: dict,
    snapshot: dict,
    db,
    *,
    validation_report: Optional[dict],
    risk_report: Optional[dict],
    backtest_metrics: Optional[dict],
    latest_report: Optional[dict],
    read_only: bool,
    quality: SubmissionQuality,
    lifecycle: SubmissionLifecycle,
    persistence: StrategyUpsertService,
    recording: ExperimentRecorder,
) -> dict[str, Any]:
    strategy_payload = dict(strategy or {})
    strategy_id = str(strategy_payload.get("id") or "").strip()
    if not strategy_id:
        raise ValueError("strategy_id is required for replay_existing_submission")
    gate3_record_only = bool(_gate3_record_only_enabled())
    execution_options = SubmissionExecutionOptions(read_only=bool(read_only or gate3_record_only))
    quality_report_options = SubmissionExecutionOptions(
        read_only=read_only,
        record_only=gate3_record_only,
    )
    name = str(strategy_payload.get("name") or strategy_id).strip()
    report = dict(latest_report or {})
    metrics = dict(backtest_metrics or report.get("backtest_metrics") or {})
    candidate = _build_replay_candidate(
        strategy_payload,
        latest_report=report,
        backtest_metrics=metrics,
    )
    semantic_audit: dict[str, Any] = {}
    if _semantic_contract_feature_enabled():
        candidate = ensure_candidate_semantic_contract(candidate)
        candidate["confidence_contract"] = synthesize_confidence_contract(candidate)
        semantic_audit = audit_candidate_semantic_contract(candidate)
        candidate = _apply_candidate_semantic_contract(candidate, semantic_audit)
    incubation_budget = dict(candidate.get("incubation_budget") or {})
    incubation_budget_track = (
        str(
            incubation_budget.get("track")
            or dict(report.get("summary") or {}).get("incubation_budget_track")
            or "formal_incubation"
        )
        .strip()
        .lower()
        or "formal_incubation"
    )
    run_submission_quality_gate = quality.gate_runner
    gate = await run_submission_quality_gate(
        db,
        {**strategy_payload, "status": strategy_payload.get("status")},
        validation_report=validation_report,
        risk_report=risk_report,
        backtest_metrics={
            **dict(metrics or {}),
            "trade_count": metrics.get("trade_count"),
            "trades_count": metrics.get("trades_count"),
        },
        incubation_budget_track=incubation_budget_track,
    )
    gate = SubmissionPolicy._apply_factory_submission_policy(
        candidate,
        name=name,
        gate=gate,
        backtest_metrics=metrics,
        refresh_existing=False,
    )
    if _semantic_contract_feature_enabled():
        gate = _apply_semantic_contract_gate(gate, semantic_audit)
    submission_action = AdmissionPlan._resolve_submission_action_plan(
        gate,
        candidate=candidate,
        refresh_existing=False,
        existing_status=str(strategy_payload.get("status") or "submitted"),
        incubation_budget_track=incubation_budget_track,
        read_only=read_only,
    )
    submission_lane = str(submission_action.get("submission_lane") or "deferred_submission")
    final_status = str(submission_action.get("final_status") or strategy_payload.get("status") or "submitted")
    candidate = AdmissionPlan._apply_runtime_bootstrap_contract(
        candidate,
        submission_lane=submission_lane,
        runtime_bootstrap_eligible=bool(submission_action.get("runtime_bootstrap_eligible")),
        runtime_bootstrap_budget_tier=str(submission_action.get("runtime_bootstrap_budget_tier") or "") or None,
    )
    strategy_payload = {
        **strategy_payload,
        "params": {
            **dict(strategy_payload.get("params") or {}),
            "runtime_playbook": dict(candidate.get("runtime_playbook") or {}),
        },
    }
    quality_report = SubmissionPolicy._build_quality_report(
        strategy_id=strategy_id,
        candidate=candidate,
        snapshot=snapshot,
        backtest_metrics=metrics,
        quality_gate=gate,
        validation_report=validation_report,
        risk_report=risk_report,
        final_status=final_status,
        submission_lane=submission_lane,
    )
    quality_report = _enrich_quality_report_v2(
        quality_report,
        candidate=candidate,
        gate=gate,
        final_status=final_status,
    )
    if gate3_record_only:
        post_gate = await recording.record_only(
            db,
            strategy_id=strategy_id,
            name=name,
            candidate=candidate,
            snapshot=snapshot,
            gate=gate,
            quality_report=quality_report,
            validation_report=validation_report,
            risk_report=risk_report,
            metrics=metrics,
            submission_action=submission_action,
            submission_lane=submission_lane,
            final_status=final_status,
            read_only=read_only,
            replay=True,
        )
    else:
        post_gate = await lifecycle.handle_new_candidate(
            strategy_id=strategy_id,
            name=name,
            candidate=candidate,
            data=strategy_payload,
            gate=gate,
            quality_report=quality_report,
            backtest_metrics=metrics,
            snapshot=snapshot,
            validation_report=validation_report,
            risk_report=risk_report,
            db=db,
            submission_lane=submission_lane,
            submission_action=submission_action,
            options=execution_options,
        )
    final_status = str(post_gate.get("final_status") or final_status)
    submission_lane = str(post_gate.get("submission_lane") or submission_lane)
    await persistence.save_quality_report(
        db,
        strategy_id,
        quality_report,
        options=quality_report_options,
    )
    return {
        "strategy_id": strategy_id,
        "name": name,
        "status": final_status,
        "submission_lane": submission_lane,
        "incubation_budget_track": incubation_budget_track,
        "admission_decision_contract_version": submission_action.get("admission_decision_contract_version"),
        "admission_decision": submission_action.get("admission_decision"),
        "gate": dict(gate or {}),
        "quality_report": quality_report,
        "diagnostic_only": bool(read_only),
        **dict(post_gate or {}),
    }
