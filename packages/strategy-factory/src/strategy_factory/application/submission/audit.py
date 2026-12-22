"""Attach the observed state transition to a quality report."""

from __future__ import annotations

from typing import Optional


def apply_action_audit(
    quality_report: Optional[dict],
    *,
    final_status: str,
    submission_lane: str,
    submission_audit: Optional[dict] = None,
) -> dict:
    report = quality_report if isinstance(quality_report, dict) else {}
    summary = dict(report.get("summary") or {})
    audit = dict(submission_audit or {})
    summary["status_after_review"] = final_status
    summary["final_status"] = final_status
    summary["submission_lane"] = submission_lane
    report["final_status"] = final_status
    report["submission_lane"] = submission_lane
    field_names = (
        "live_review_ready",
        "paper_lane_ready",
        "paper_account_id",
        "paper_account_status",
        "incubation_factory_required",
        "paper_observation_backlog_status",
        "paper_observation_handoff_warning",
        "diagnostic_observation",
        "diagnostic_lane_ready",
        "diagnostic_account_id",
        "diagnostic_account_status",
        "diagnostic_fingerprint",
        "diagnostic_guard",
        "diagnostic_reason",
        "diagnostic_reason_code",
        "diagnostic_ttl_days",
        "admission_layer",
        "live_review_account_id",
        "runtime_control_mode",
        "runtime_control_status",
        "promotion_review_id",
        "promotion_review_status",
        "promotion_review_recommendation",
        "promotion_review_score",
        "pool_admission_applied",
        "promotion_applied_transition",
        "trade_prediction_promotion_gate",
        "trade_prediction_promotion_gate_enabled",
        "trade_prediction_promotion_gate_hard_block",
        "trade_prediction_promotion_gate_reasons",
        "runtime_bootstrap_eligible",
        "runtime_bootstrap_reason",
        "runtime_bootstrap_budget_tier",
        "runtime_playbook_present",
        "runtime_contract_missing_fields",
        "wide_intake_admitted",
        "observe_intake_requested",
        "pre_observe_hard_reject_reasons",
        "strategy_type_registered",
        "formal_track_requested",
        "formal_track_auto_corrected",
        "formal_track_eligible",
        "formal_track_blockers",
        "observe_first_intake_requested",
        "planned_submission_lane",
        "planned_final_status",
        "incubation_budget_track",
        "incubation_budget_rank",
        "incubation_budget_priority_score",
        "incubation_budget_exploration_candidate",
        "execution_semantic_mode",
        "execution_semantic_gap",
        "execution_semantic_gap_reasons",
        "dsl_required",
        "dsl_compiled",
        "semantic_runtime_match",
        "runtime_family_data_source",
        "proxy_runtime_used",
        "diagnostic_only",
        "execution_readiness_tier",
        "semantic_contract_missing_fields",
        "trade_prediction_contract_status",
        "trade_prediction_contract_hash",
        "trade_prediction_contract_missing_fields",
        "trade_prediction_contract_reject_reasons",
        "trade_prediction_contract_observation_gap",
        "submission_action",
        "submission_action_type",
        "submission_action_trigger",
        "submission_action_gaps",
        "submission_action_fallback_conditions",
        "submission_action_next_step",
        "submission_action_completed",
    )
    clearable_fields = {"submission_action_next_step"}
    for field_name in field_names:
        if field_name not in audit:
            continue
        value = audit.get(field_name)
        if value in (None, [], {}, "") and field_name not in clearable_fields:
            continue
        summary[field_name] = value
        report[field_name] = value
    report["summary"] = summary
    return report
