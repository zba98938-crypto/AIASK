"""Budget feedback contracts, research controls and the public scoring API."""
from __future__ import annotations

import logging
from typing import Any

from ..domain.constants import (
    FACTORY_BACKLOG_RELAX_ENABLED,
    FACTORY_BACKLOG_RELAX_PRIORITY_PENALTY,
)
from .budget.controls import (
    CONTROL_MODE_SEVERITY,
    DUAL_AXIS_BUDGET_ACTION_RETAIN_FAMILY_REDUCE_BUDGET,
    _derive_scope_control,
    _derive_skill_scope_control,
    _promotion_review_score_blocks_budget as _promotion_review_score_blocks_budget,
)
from .budget.inputs import (
    FEEDBACK_METRIC_KEYS as FEEDBACK_METRIC_KEYS,
    _coerce_mapping,
    _metric_present,
    _metric_value,
    _safe_int,
    extract_feedback_root,
    normalize_text,
    safe_float,
)
from .budget.resolution import (
    resolve_feedback_metrics,
    resolve_task_feedback_metrics,
)
from .budget.scopes import (
    _resolve_research_task_source,
    derive_target_pool_id,
    extract_feedback_families as extract_feedback_families,
    extract_generator_mode,
    extract_holding_bucket,
    extract_target_pool_id as extract_target_pool_id,
)
from .budget.scoring import (
    compute_budget_multiplier as compute_budget_multiplier,
    compute_failure_penalty_adjustment as compute_failure_penalty_adjustment,
    compute_priority_adjustment as compute_priority_adjustment,
    compute_skill_budget_multiplier as compute_skill_budget_multiplier,
    compute_skill_failure_penalty_adjustment as compute_skill_failure_penalty_adjustment,
    compute_skill_priority_adjustment as compute_skill_priority_adjustment,
)

logger = logging.getLogger(__name__)

LIFECYCLE_FEEDBACK_INPUT_CONTRACT_VERSION = "strategy_factory.lifecycle_feedback_input.v1"
FEEDBACK_SCOPE_NAMES: tuple[str, ...] = (
    "target_pool_feedback",
    "generator_mode_feedback",
    "holding_bucket_feedback",
)

RELAXABLE_RESEARCH_CONTROL_REASON_MARKERS: tuple[str, ...] = (
    "zero_signal_backlog",
    "low_signal_backlog",
    "forward_window_coverage",
    "promotion_ready_gap",
    "promotion_review_gap",
    "evidence_debt",
)
HARD_RESEARCH_CONTROL_REASON_MARKERS: tuple[str, ...] = (
    "runtime_alert_pressure",
    "paper_hit_ratio",
    "paper_skill_lcb",
    "paper_recent_skill_lcb",
    "paper_stability_gap",
    "turnover_or_crowding",
    "open_risk_load",
    "promotion_review_rejected",
    "promotion_review_score_freeze",
    "promotion_review_score_suppress",
)
def _count_feedback_scopes(
    feedback_root: dict[str, Any],
    *,
    scope_name: str,
) -> int:
    count = 0
    for bucket in feedback_root.values():
        if not isinstance(bucket, dict):
            continue
        count += len(dict(bucket.get(scope_name) or {}))
    return count


def _sum_feedback_metric(
    feedback_root: dict[str, Any],
    *,
    metric_name: str,
) -> int:
    total = 0
    for bucket in feedback_root.values():
        if not isinstance(bucket, dict):
            continue
        total += _safe_int(bucket.get(metric_name))
    return total


def _average_feedback_metric(
    feedback_root: dict[str, Any],
    *,
    metric_name: str,
    default: float,
) -> float:
    weighted_total = 0.0
    total_weight = 0.0
    for bucket in feedback_root.values():
        if not isinstance(bucket, dict):
            continue
        value = _metric_value(bucket, metric_name)
        if value is None:
            continue
        weight = max(_safe_int(bucket.get("strategy_count")), 1)
        weighted_total += float(value) * weight
        total_weight += float(weight)
    return round(weighted_total / total_weight, 4) if total_weight else round(float(default), 4)


def _family_control_mode_counts(
    feedback_root: dict[str, Any],
    *,
    signal_mode: str,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for bucket in feedback_root.values():
        if not isinstance(bucket, dict):
            continue
        if signal_mode == "skill":
            mode = normalize_text(
                _derive_skill_scope_control(dict(bucket), scope_name="family").get("mode")
            )
        else:
            mode = normalize_text(
                _derive_scope_control(dict(bucket), scope_name="family").get("mode")
            )
        counts[mode or "normal"] = counts.get(mode or "normal", 0) + 1
    return counts


def _merge_feedback_count_maps(*mappings: Any) -> dict[str, int]:
    merged: dict[str, int] = {}
    for mapping in mappings:
        for key, value in dict(mapping or {}).items():
            token = str(key or "").strip()
            if not token:
                continue
            merged[token] = merged.get(token, 0) + _safe_int(value)
    return merged

def normalize_feedback_input_contract(
    snapshot_or_feedback: Any,
    *,
    reason: str | None = None,
    summary: dict[str, Any] | None = None,
    available: bool | None = None,
) -> dict[str, Any]:
    payload = _coerce_mapping(snapshot_or_feedback)
    feedback_root = extract_feedback_root(payload)
    summary_payload = dict(payload.get("summary") or {})
    if isinstance(summary, dict):
        summary_payload.update(summary)
    family_count = int(summary_payload.get("family_count") or len(feedback_root))
    target_pool_scope_count = int(
        summary_payload.get("target_pool_scope_count")
        or _count_feedback_scopes(feedback_root, scope_name="target_pool_feedback")
    )
    generator_mode_scope_count = int(
        summary_payload.get("generator_mode_scope_count")
        or _count_feedback_scopes(feedback_root, scope_name="generator_mode_feedback")
    )
    holding_bucket_scope_count = int(
        summary_payload.get("holding_bucket_scope_count")
        or _count_feedback_scopes(feedback_root, scope_name="holding_bucket_feedback")
    )
    contract_available = bool(feedback_root) if available is None else bool(available)
    resolved_reason = str(
        reason
        if reason is not None
        else payload.get("reason")
        or ("feedback_unavailable" if not contract_available else "")
    ).strip() or None
    if contract_available and resolved_reason == "feedback_unavailable":
        resolved_reason = None
    paper_hit_ratio = (
        safe_float(summary_payload.get("paper_hit_ratio"), 0.5)
        if "paper_hit_ratio" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="paper_hit_ratio",
            default=0.5,
        )
    )
    paper_skill_lcb = (
        safe_float(summary_payload.get("paper_skill_lcb"))
        if "paper_skill_lcb" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="paper_skill_lcb",
            default=0.0,
        )
    )
    paper_recent_skill_lcb = (
        safe_float(summary_payload.get("paper_recent_skill_lcb"))
        if "paper_recent_skill_lcb" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="paper_recent_skill_lcb",
            default=0.0,
        )
    )
    paper_stability_gap = (
        safe_float(summary_payload.get("paper_stability_gap"))
        if "paper_stability_gap" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="paper_stability_gap",
            default=0.0,
        )
    )
    paper_coverage_ratio = (
        safe_float(summary_payload.get("paper_coverage_ratio"), 1.0)
        if "paper_coverage_ratio" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="paper_coverage_ratio",
            default=1.0,
        )
    )
    execution_conversion_efficiency_observed_count = int(
        summary_payload.get("execution_conversion_efficiency_observed_count")
        or sum(
            1
            for bucket in feedback_root.values()
            if isinstance(bucket, dict)
            and _metric_present(dict(bucket), "execution_conversion_efficiency")
        )
    )
    execution_conversion_efficiency = (
        safe_float(summary_payload.get("execution_conversion_efficiency"))
        if "execution_conversion_efficiency" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="execution_conversion_efficiency",
            default=0.0,
        )
    )
    raw_validation_a_rate = (
        safe_float(summary_payload.get("raw_validation_a_rate"))
        if "raw_validation_a_rate" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="raw_validation_a_rate",
            default=0.0,
        )
    )
    raw_validation_b_rate = (
        safe_float(summary_payload.get("raw_validation_b_rate"))
        if "raw_validation_b_rate" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="raw_validation_b_rate",
            default=0.0,
        )
    )
    raw_validation_c_rate = (
        safe_float(summary_payload.get("raw_validation_c_rate"))
        if "raw_validation_c_rate" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="raw_validation_c_rate",
            default=0.0,
        )
    )
    raw_validation_d_rate = (
        safe_float(summary_payload.get("raw_validation_d_rate"))
        if "raw_validation_d_rate" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="raw_validation_d_rate",
            default=0.0,
        )
    )
    raw_validation_total_score_mean = (
        safe_float(summary_payload.get("raw_validation_total_score_mean"))
        if "raw_validation_total_score_mean" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="raw_validation_total_score_mean",
            default=0.0,
        )
    )
    strict_incubation_ready_rate = (
        safe_float(summary_payload.get("strict_incubation_ready_rate"))
        if "strict_incubation_ready_rate" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="strict_incubation_ready_rate",
            default=0.0,
        )
    )
    live_candidate_ready_rate = (
        safe_float(summary_payload.get("live_candidate_ready_rate"))
        if "live_candidate_ready_rate" in summary_payload
        else _average_feedback_metric(
            feedback_root,
            metric_name="live_candidate_ready_rate",
            default=0.0,
        )
    )
    legacy_control_mode_counts = (
        _merge_feedback_count_maps(summary_payload.get("legacy_control_mode_counts"))
        if "legacy_control_mode_counts" in summary_payload
        else _family_control_mode_counts(feedback_root, signal_mode="legacy")
    )
    skill_control_mode_counts = (
        _merge_feedback_count_maps(summary_payload.get("skill_control_mode_counts"))
        if "skill_control_mode_counts" in summary_payload
        else _family_control_mode_counts(feedback_root, signal_mode="skill")
    )
    dual_axis_summary = (
        {
            "budget_action_counts": _merge_feedback_count_maps(
                summary_payload.get("budget_action_counts")
            ),
            "execution_optimization_queue_count": _safe_int(
                summary_payload.get("execution_optimization_queue_count")
            ),
            "small_budget_observe_count": _safe_int(
                summary_payload.get("small_budget_observe_count")
            ),
            "prioritize_scale_count": _safe_int(
                summary_payload.get("prioritize_scale_count")
            ),
            "cool_or_freeze_count": _safe_int(
                summary_payload.get("cool_or_freeze_count")
            ),
            "retain_family_reduce_budget_count": _safe_int(
                summary_payload.get("retain_family_reduce_budget_count")
            ),
            "dual_axis_action_family_count": _safe_int(
                summary_payload.get("dual_axis_action_family_count")
            ),
        }
        if any(
            key in summary_payload
            for key in (
                "budget_action_counts",
                "execution_optimization_queue_count",
                "small_budget_observe_count",
                "prioritize_scale_count",
                "cool_or_freeze_count",
                "retain_family_reduce_budget_count",
                "dual_axis_action_family_count",
            )
        )
        else _dual_axis_feedback_summary(feedback_root)
    )
    normalized_summary = {
        **summary_payload,
        "family_count": family_count,
        "seeded_family_count": int(summary_payload.get("seeded_family_count") or family_count),
        "strategy_count": int(summary_payload.get("strategy_count") or 0),
        "runtime_alert_count": int(summary_payload.get("runtime_alert_count") or 0),
        "runtime_risk_event_count": int(summary_payload.get("runtime_risk_event_count") or 0),
        "signal_count_total": int(
            summary_payload.get("signal_count_total")
            or _sum_feedback_metric(feedback_root, metric_name="signal_count_total")
        ),
        "zero_signal_strategy_count": int(
            summary_payload.get("zero_signal_strategy_count")
            or _sum_feedback_metric(feedback_root, metric_name="zero_signal_strategy_count")
        ),
        "low_signal_strategy_count": int(
            summary_payload.get("low_signal_strategy_count")
            or _sum_feedback_metric(feedback_root, metric_name="low_signal_strategy_count")
        ),
        "observed_forward_window_count": int(
            summary_payload.get("observed_forward_window_count")
            or _sum_feedback_metric(feedback_root, metric_name="observed_forward_window_count")
        ),
        "missing_forward_window_count": int(
            summary_payload.get("missing_forward_window_count")
            or _sum_feedback_metric(feedback_root, metric_name="missing_forward_window_count")
        ),
        "expected_forward_window_count": int(
            summary_payload.get("expected_forward_window_count")
            or _sum_feedback_metric(feedback_root, metric_name="expected_forward_window_count")
        ),
        "promotion_ready_count": int(
            summary_payload.get("promotion_ready_count")
            or _sum_feedback_metric(feedback_root, metric_name="promotion_ready_count")
        ),
        "evidence_debt_strategy_count": int(
            summary_payload.get("evidence_debt_strategy_count")
            or _sum_feedback_metric(feedback_root, metric_name="evidence_debt_strategy_count")
        ),
        "promotion_review_count": int(
            summary_payload.get("promotion_review_count")
            or _sum_feedback_metric(feedback_root, metric_name="promotion_review_count")
        ),
        "pending_maturity_not_ready_strategy_count": int(
            summary_payload.get("pending_maturity_not_ready_strategy_count")
            or 0
        ),
        "past_due_not_ready_strategy_count": int(
            summary_payload.get("past_due_not_ready_strategy_count")
            or 0
        ),
        "target_pool_scope_count": target_pool_scope_count,
        "generator_mode_scope_count": generator_mode_scope_count,
        "holding_bucket_scope_count": holding_bucket_scope_count,
        "promotion_review_status_counts": (
            _merge_feedback_count_maps(summary_payload.get("promotion_review_status_counts"))
            if dict(summary_payload.get("promotion_review_status_counts") or {})
            else _merge_feedback_count_maps(
                *[
                    dict(bucket.get("promotion_review_status_counts") or {})
                    for bucket in feedback_root.values()
                    if isinstance(bucket, dict)
                ]
            )
        ),
        "promotion_review_recommendation_counts": (
            _merge_feedback_count_maps(summary_payload.get("promotion_review_recommendation_counts"))
            if dict(summary_payload.get("promotion_review_recommendation_counts") or {})
            else _merge_feedback_count_maps(
                *[
                    dict(bucket.get("promotion_review_recommendation_counts") or {})
                    for bucket in feedback_root.values()
                    if isinstance(bucket, dict)
                ]
            )
        ),
        "paper_hit_ratio": round(paper_hit_ratio, 4),
        "paper_skill_lcb": round(paper_skill_lcb, 4),
        "paper_recent_skill_lcb": round(paper_recent_skill_lcb, 4),
        "paper_stability_gap": round(paper_stability_gap, 4),
        "paper_coverage_ratio": round(paper_coverage_ratio, 4),
        "execution_conversion_efficiency": (
            round(execution_conversion_efficiency, 4)
            if execution_conversion_efficiency_observed_count > 0
            else None
        ),
        "execution_conversion_efficiency_observed_count": (
            execution_conversion_efficiency_observed_count
        ),
        "raw_validation_a_rate": round(raw_validation_a_rate, 4),
        "raw_validation_b_rate": round(raw_validation_b_rate, 4),
        "raw_validation_c_rate": round(raw_validation_c_rate, 4),
        "raw_validation_d_rate": round(raw_validation_d_rate, 4),
        "raw_validation_total_score_mean": round(raw_validation_total_score_mean, 4),
        "strict_incubation_ready_rate": round(strict_incubation_ready_rate, 4),
        "live_candidate_ready_rate": round(live_candidate_ready_rate, 4),
        "legacy_control_mode_counts": legacy_control_mode_counts,
        "skill_control_mode_counts": skill_control_mode_counts,
        "budget_action_counts": dict(dual_axis_summary.get("budget_action_counts") or {}),
        "execution_optimization_queue_count": int(
            dual_axis_summary.get("execution_optimization_queue_count") or 0
        ),
        "small_budget_observe_count": int(
            dual_axis_summary.get("small_budget_observe_count") or 0
        ),
        "prioritize_scale_count": int(
            dual_axis_summary.get("prioritize_scale_count") or 0
        ),
        "cool_or_freeze_count": int(dual_axis_summary.get("cool_or_freeze_count") or 0),
        "retain_family_reduce_budget_count": int(
            dual_axis_summary.get("retain_family_reduce_budget_count") or 0
        ),
        "dual_axis_action_family_count": int(
            dual_axis_summary.get("dual_axis_action_family_count") or 0
        ),
    }
    strategy_count = int(normalized_summary.get("strategy_count") or 0)
    expected_forward_window_count = int(normalized_summary.get("expected_forward_window_count") or 0)
    zero_signal_ratio = (
        round(int(normalized_summary.get("zero_signal_strategy_count") or 0) / strategy_count, 4)
        if strategy_count
        else 0.0
    )
    low_signal_ratio = (
        round(int(normalized_summary.get("low_signal_strategy_count") or 0) / strategy_count, 4)
        if strategy_count
        else 0.0
    )
    forward_window_coverage_ratio = (
        round(
            int(normalized_summary.get("observed_forward_window_count") or 0)
            / expected_forward_window_count,
            4,
        )
        if expected_forward_window_count
        else 1.0
    )
    promotion_ready_ratio = (
        round(int(normalized_summary.get("promotion_ready_count") or 0) / strategy_count, 4)
        if strategy_count
        else 1.0
    )
    promotion_review_coverage_ratio = (
        round(int(normalized_summary.get("promotion_review_count") or 0) / strategy_count, 4)
        if strategy_count
        else 1.0
    )
    evidence_debt_ratio = round(
        min(
            max(
                zero_signal_ratio * 0.45
                + (1.0 - forward_window_coverage_ratio) * 0.25
                + (1.0 - promotion_ready_ratio) * 0.15
                + (1.0 - promotion_review_coverage_ratio) * 0.15,
                0.0,
            ),
            1.0,
        ),
        4,
    )
    gate_failure_rate = round(1.0 - promotion_ready_ratio, 4)
    trace_completeness_ratio = round(1.0 - evidence_debt_ratio, 4)
    admission_quality_objective = round(
        min(
            max(
                promotion_ready_ratio * 0.35
                + forward_window_coverage_ratio * 0.20
                + promotion_review_coverage_ratio * 0.15
                + trace_completeness_ratio * 0.15
                + (1.0 - gate_failure_rate) * 0.15,
                0.0,
            ),
            1.0,
        ),
        4,
    )
    paper_hit_ratio = min(max(safe_float(normalized_summary.get("paper_hit_ratio"), 0.5), 0.0), 1.0)
    paper_skill_lcb = min(max(safe_float(normalized_summary.get("paper_skill_lcb"), 0.0), -1.0), 1.0)
    realized_turnover = min(max(safe_float(normalized_summary.get("realized_turnover"), 0.0), 0.0), 2.0)
    high_precision_objective = round(
        min(
            max(
                promotion_ready_ratio * 0.25
                + trace_completeness_ratio * 0.15
                + (1.0 - gate_failure_rate) * 0.15
                + max(paper_hit_ratio - 0.5, 0.0) * 0.20
                + max(paper_skill_lcb, 0.0) * 0.15
                + max(0.8 - realized_turnover, 0.0) * 0.10,
                0.0,
            ),
            1.0,
        ),
        4,
    )
    normalized_summary.update(
        {
            "zero_signal_ratio": zero_signal_ratio,
            "low_signal_ratio": low_signal_ratio,
            "forward_window_coverage_ratio": forward_window_coverage_ratio,
            "promotion_ready_ratio": promotion_ready_ratio,
            "promotion_review_coverage_ratio": promotion_review_coverage_ratio,
            "evidence_debt_ratio": evidence_debt_ratio,
            "gate_failure_rate": gate_failure_rate,
            "trace_completeness_ratio": trace_completeness_ratio,
            "admission_quality_objective": admission_quality_objective,
            "high_precision_objective": high_precision_objective,
        }
    )
    return {
        "contract_version": LIFECYCLE_FEEDBACK_INPUT_CONTRACT_VERSION,
        "available": contract_available,
        "reason": resolved_reason if not contract_available else resolved_reason,
        "feedback": feedback_root,
        "summary": normalized_summary,
    }


def _dual_axis_feedback_summary(feedback_root: dict[str, Any]) -> dict[str, Any]:
    action_counts: dict[str, int] = {}
    execution_optimization_queue_count = 0
    small_budget_observe_count = 0
    prioritize_scale_count = 0
    cool_or_freeze_count = 0
    retain_family_reduce_budget_count = 0
    action_family_count = 0
    for family_name, raw_bucket in feedback_root.items():
        if not isinstance(raw_bucket, dict):
            continue
        metrics = resolve_feedback_metrics(feedback_root, family=str(family_name or ""))
        if not bool(metrics.get("budget_action_applied")):
            continue
        action_family_count += 1
        action = normalize_text(metrics.get("budget_feedback_action"))
        if action:
            action_counts[action] = action_counts.get(action, 0) + 1
        if bool(metrics.get("execution_optimization_queue")):
            execution_optimization_queue_count += 1
        if bool(metrics.get("small_budget_observe")):
            small_budget_observe_count += 1
        if bool(metrics.get("prioritize_scale")):
            prioritize_scale_count += 1
        if bool(metrics.get("cool_or_freeze")):
            cool_or_freeze_count += 1
        if action == DUAL_AXIS_BUDGET_ACTION_RETAIN_FAMILY_REDUCE_BUDGET:
            retain_family_reduce_budget_count += 1
    return {
        "budget_action_counts": action_counts,
        "execution_optimization_queue_count": execution_optimization_queue_count,
        "small_budget_observe_count": small_budget_observe_count,
        "prioritize_scale_count": prioritize_scale_count,
        "cool_or_freeze_count": cool_or_freeze_count,
        "retain_family_reduce_budget_count": retain_family_reduce_budget_count,
        "dual_axis_action_family_count": action_family_count,
    }


def apply_feedback_controls_to_task(
    task: dict[str, Any] | None,
    snapshot_or_feedback: Any,
) -> dict[str, Any]:
    payload = dict(task or {})
    if not payload:
        return {}

    feedback = resolve_task_feedback_metrics(snapshot_or_feedback, task=payload)
    control_mode = normalize_text(feedback.get("control_mode")) or "normal"
    target_pool_control_mode = normalize_text(feedback.get("target_pool_control_mode")) or "normal"
    holding_bucket_control_mode = normalize_text(feedback.get("holding_bucket_control_mode")) or "normal"
    generator_mode_control_mode = normalize_text(feedback.get("generator_mode_control_mode")) or "normal"

    enriched = {
        **payload,
        "feedback_family": feedback.get("family"),
        "feedback_family_candidates": list(feedback.get("family_candidates") or []),
        "target_pool_id": feedback.get("target_pool_id") or derive_target_pool_id(payload),
        "holding_period_bucket": feedback.get("holding_bucket") or extract_holding_bucket(payload),
        "generator_mode": feedback.get("generator_mode") or extract_generator_mode(payload),
        "feedback_control_mode": control_mode,
        "feedback_legacy_control_mode": normalize_text(feedback.get("legacy_control_mode")) or control_mode,
        "feedback_skill_control_mode": normalize_text(feedback.get("skill_control_mode")) or "normal",
        "feedback_target_pool_control_mode": target_pool_control_mode,
        "feedback_holding_bucket_control_mode": holding_bucket_control_mode,
        "feedback_generator_mode_control_mode": generator_mode_control_mode,
        "feedback_skill_target_pool_control_mode": normalize_text(
            feedback.get("skill_target_pool_control_mode")
        )
        or "normal",
        "feedback_skill_holding_bucket_control_mode": normalize_text(
            feedback.get("skill_holding_bucket_control_mode")
        )
        or "normal",
        "feedback_skill_generator_mode_control_mode": normalize_text(
            feedback.get("skill_generator_mode_control_mode")
        )
        or "normal",
        "feedback_control_reasons": list(feedback.get("control_reasons") or []),
        "feedback_legacy_control_reasons": list(feedback.get("legacy_control_reasons") or []),
        "feedback_skill_control_reasons": list(feedback.get("skill_control_reasons") or []),
        "feedback_cooldown_active": bool(feedback.get("cooldown_active")),
        "feedback_suppressed": bool(feedback.get("suppressed")),
        "feedback_family_freeze_active": bool(feedback.get("family_freeze_active")),
        "feedback_target_pool_freeze_active": bool(feedback.get("target_pool_freeze_active")),
        "feedback_holding_bucket_freeze_active": bool(feedback.get("holding_bucket_freeze_active")),
        "feedback_generator_mode_freeze_active": bool(feedback.get("generator_mode_freeze_active")),
        "feedback_skill_cooldown_active": bool(feedback.get("skill_cooldown_active")),
        "feedback_skill_suppressed": bool(feedback.get("skill_suppressed")),
        "feedback_skill_family_freeze_active": bool(feedback.get("skill_family_freeze_active")),
        "feedback_skill_target_pool_freeze_active": bool(
            feedback.get("skill_target_pool_freeze_active")
        ),
        "feedback_skill_holding_bucket_freeze_active": bool(
            feedback.get("skill_holding_bucket_freeze_active")
        ),
        "feedback_skill_generator_mode_freeze_active": bool(
            feedback.get("skill_generator_mode_freeze_active")
        ),
        "feedback_budget_multiplier": safe_float(feedback.get("legacy_budget_multiplier"), 1.0),
        "feedback_priority_adjustment": safe_float(feedback.get("legacy_priority_adjustment")),
        "feedback_failure_penalty_adjustment": safe_float(
            feedback.get("legacy_failure_penalty_adjustment")
        ),
        "feedback_legacy_budget_multiplier": safe_float(
            feedback.get("legacy_budget_multiplier"),
            1.0,
        ),
        "feedback_legacy_priority_adjustment": safe_float(
            feedback.get("legacy_priority_adjustment")
        ),
        "feedback_skill_budget_multiplier": safe_float(
            feedback.get("skill_budget_multiplier"),
            1.0,
        ),
        "feedback_skill_priority_adjustment": safe_float(
            feedback.get("skill_priority_adjustment")
        ),
        "feedback_skill_failure_penalty_adjustment": safe_float(
            feedback.get("skill_failure_penalty_adjustment")
        ),
        "feedback_effective_signal": feedback.get("effective_feedback_signal") or "legacy_paper_hit_ratio",
        "feedback_execution_conversion_efficiency": (
            safe_float(feedback.get("execution_conversion_efficiency"))
            if feedback.get("execution_conversion_efficiency_available")
            else None
        ),
        "feedback_execution_conversion_efficiency_available": bool(
            feedback.get("execution_conversion_efficiency_available")
        ),
        "feedback_budget_action": feedback.get("budget_feedback_action"),
        "feedback_budget_action_applied": bool(feedback.get("budget_action_applied")),
        "feedback_prediction_axis": feedback.get("prediction_axis"),
        "feedback_execution_axis": feedback.get("execution_axis"),
        "feedback_retain_family": bool(feedback.get("retain_family")),
        "feedback_reduce_budget": bool(feedback.get("reduce_budget")),
        "feedback_execution_optimization_queue": bool(
            feedback.get("execution_optimization_queue")
        ),
        "feedback_small_budget_observe": bool(feedback.get("small_budget_observe")),
        "feedback_prioritize_scale": bool(feedback.get("prioritize_scale")),
        "feedback_cool_or_freeze": bool(feedback.get("cool_or_freeze")),
        "feedback_no_expansion": bool(feedback.get("no_expansion")),
        "feedback_metrics": feedback,
    }

    try:
        original_priority = int(enriched.get("priority") or 0)
    except Exception:
        original_priority = 0
    try:
        original_generation_limit = int(enriched.get("generation_limit") or 0)
    except Exception:
        original_generation_limit = 0

    if control_mode == "cooldown":
        adjusted_priority = original_priority + int(round(safe_float(feedback.get("priority_adjustment"), -6.0)))
        enriched["priority"] = max(1, adjusted_priority) if original_priority > 0 else max(1, adjusted_priority)
        if original_generation_limit > 0:
            enriched["generation_limit"] = max(1, min(original_generation_limit, 1))
        enriched["feedback_generation_limited"] = True
    elif control_mode in {"suppress", "freeze"}:
        enriched["feedback_generation_blocked"] = True
        enriched["feedback_generation_block_reason"] = control_mode

    return enriched


def _extract_control_reasons(payload: dict[str, Any] | None) -> list[str]:
    item = dict(payload or {})
    raw_reasons = item.get("feedback_control_reasons")
    if raw_reasons is None:
        raw_reasons = item.get("control_reasons")
    return [
        normalize_text(reason)
        for reason in list(raw_reasons or [])
        if normalize_text(reason)
    ]


def _uses_bulk_matrix_plan(payload: dict[str, Any] | None) -> bool:
    item = dict(payload or {})
    if normalize_text(item.get("task_source")) != "bulk_stock_matrix":
        return False
    for key in (
        "matrix_budget_slot",
        "matrix_plan_slot",
        "matrix_allocation_pass",
        "matrix_family_rank",
        "matrix_stock_rank",
        "matrix_shard_id",
        "matrix_batch_id",
    ):
        try:
            if int(item.get(key) or 0) > 0:
                return True
        except Exception as _swallowed:
            logger.warning("packages/strategy-factory/src/strategy_factory/application/_budget_feedback.py:2143: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            continue
    if safe_float(item.get("stock_family_priority"), 0.0) > 0.0:
        return True
    return bool(item.get("stock_family_allocation_source"))


def _supports_relaxed_research_backlog_control(payload: dict[str, Any] | None) -> bool:
    task_source = _resolve_research_task_source(payload)
    return task_source in {"bulk_stock_matrix", "snapshot"}


def resolve_relaxed_research_control_mode(payload: dict[str, Any] | None = None) -> str:
    item = dict(payload or {})
    if _resolve_research_task_source(item) in {"bulk_stock_matrix", "snapshot"}:
        return "normal"
    if _uses_bulk_matrix_plan(payload):
        return "normal"
    return "cooldown"


def _resolve_research_control_relax_reason(
    payload: dict[str, Any] | None,
    *,
    relaxed_mode: str,
) -> str:
    task_source = _resolve_research_task_source(payload)
    lane = "snapshot_research" if task_source == "snapshot" else "bulk_research"
    return (
        f"{lane}_backlog_normal_throttle"
        if relaxed_mode == "normal"
        else f"{lane}_backlog_cooldown"
    )


def is_relaxable_feedback_backlog_control(payload: dict[str, Any] | None) -> bool:
    reasons = _extract_control_reasons(payload)
    if not reasons:
        return False
    if any(
        any(marker in reason for marker in HARD_RESEARCH_CONTROL_REASON_MARKERS)
        for reason in reasons
    ):
        return False
    return all(
        any(marker in reason for marker in RELAXABLE_RESEARCH_CONTROL_REASON_MARKERS)
        for reason in reasons
    )


def relax_feedback_control_for_research_task(
    task: dict[str, Any] | None,
) -> dict[str, Any]:
    payload = dict(task or {})
    if not payload:
        return {}
    if not FACTORY_BACKLOG_RELAX_ENABLED:
        return payload

    if not _supports_relaxed_research_backlog_control(payload):
        return payload

    control_mode = normalize_text(payload.get("feedback_control_mode")) or "normal"
    if control_mode not in {"suppress", "freeze"}:
        return payload
    if not is_relaxable_feedback_backlog_control(payload):
        return payload

    relaxed = dict(payload)
    relaxed_mode = resolve_relaxed_research_control_mode(relaxed)
    relaxed["feedback_control_original_mode"] = control_mode
    relaxed["feedback_control_mode"] = relaxed_mode
    relaxed["feedback_generation_blocked"] = False
    relaxed.pop("feedback_generation_block_reason", None)
    relaxed["feedback_generation_limited"] = True
    relaxed["feedback_relaxed_throttle_active"] = True
    relaxed["feedback_control_relaxed"] = True
    relaxed["feedback_control_relaxed_mode"] = relaxed_mode
    relaxed["feedback_control_relax_reason"] = _resolve_research_control_relax_reason(
        relaxed,
        relaxed_mode=relaxed_mode,
    )

    try:
        generation_limit = int(relaxed.get("generation_limit") or 0)
    except Exception:
        generation_limit = 0
    relaxed["generation_limit"] = 1 if generation_limit <= 0 else max(1, min(generation_limit, 1))

    try:
        priority = int(relaxed.get("priority") or 0)
    except Exception:
        priority = 0
    if priority > 0:
        relaxed["priority"] = max(1, priority - int(FACTORY_BACKLOG_RELAX_PRIORITY_PENALTY))

    feedback_metrics = dict(relaxed.get("feedback_metrics") or {})
    if feedback_metrics:
        feedback_metrics["control_mode"] = relaxed_mode
        feedback_metrics["cooldown_active"] = relaxed_mode == "cooldown"
        feedback_metrics["suppressed"] = False
        feedback_metrics["relaxed_throttle_active"] = True
        relaxed["feedback_metrics"] = feedback_metrics

    reasons = _extract_control_reasons(relaxed)
    relax_reason = str(relaxed.get("feedback_control_relax_reason") or "").strip()
    if relax_reason and relax_reason not in reasons:
        reasons.append(relax_reason)
    relaxed["feedback_control_reasons"] = reasons
    return relaxed


def summarize_task_feedback_controls(tasks: list[dict[str, Any]] | None) -> dict[str, Any]:
    control_mode_counts: dict[str, int] = {}
    legacy_control_mode_counts: dict[str, int] = {}
    skill_control_mode_counts: dict[str, int] = {}
    target_pool_control_mode_counts: dict[str, int] = {}
    holding_bucket_control_mode_counts: dict[str, int] = {}
    generator_mode_control_mode_counts: dict[str, int] = {}
    skill_target_pool_control_mode_counts: dict[str, int] = {}
    skill_holding_bucket_control_mode_counts: dict[str, int] = {}
    skill_generator_mode_control_mode_counts: dict[str, int] = {}
    suppressed_families: list[str] = []
    suppressed_target_pools: list[str] = []
    suppressed_holding_buckets: list[str] = []
    suppressed_generator_modes: list[str] = []
    blocked_task_count = 0
    cooldown_task_count = 0
    limited_task_count = 0
    relaxed_task_count = 0
    budget_action_counts: dict[str, int] = {}
    execution_optimization_queue_count = 0
    small_budget_observe_count = 0
    prioritize_scale_count = 0
    cool_or_freeze_count = 0

    def _append_unique(bucket: list[str], value: Any) -> None:
        token = str(value or "").strip()
        if token and token not in bucket:
            bucket.append(token)

    for item in list(tasks or []):
        task = dict(item or {})
        control_mode = normalize_text(task.get("feedback_control_mode")) or "normal"
        legacy_control_mode = (
            normalize_text(task.get("feedback_legacy_control_mode")) or control_mode
        )
        skill_control_mode = normalize_text(task.get("feedback_skill_control_mode")) or "normal"
        target_pool_control_mode = normalize_text(task.get("feedback_target_pool_control_mode")) or "normal"
        holding_bucket_control_mode = (
            normalize_text(task.get("feedback_holding_bucket_control_mode")) or "normal"
        )
        generator_mode_control_mode = normalize_text(task.get("feedback_generator_mode_control_mode")) or "normal"
        skill_target_pool_control_mode = (
            normalize_text(task.get("feedback_skill_target_pool_control_mode")) or "normal"
        )
        skill_holding_bucket_control_mode = (
            normalize_text(task.get("feedback_skill_holding_bucket_control_mode")) or "normal"
        )
        skill_generator_mode_control_mode = (
            normalize_text(task.get("feedback_skill_generator_mode_control_mode")) or "normal"
        )
        control_mode_counts[control_mode] = control_mode_counts.get(control_mode, 0) + 1
        legacy_control_mode_counts[legacy_control_mode] = (
            legacy_control_mode_counts.get(legacy_control_mode, 0) + 1
        )
        skill_control_mode_counts[skill_control_mode] = (
            skill_control_mode_counts.get(skill_control_mode, 0) + 1
        )
        target_pool_control_mode_counts[target_pool_control_mode] = (
            target_pool_control_mode_counts.get(target_pool_control_mode, 0) + 1
        )
        holding_bucket_control_mode_counts[holding_bucket_control_mode] = (
            holding_bucket_control_mode_counts.get(holding_bucket_control_mode, 0) + 1
        )
        generator_mode_control_mode_counts[generator_mode_control_mode] = (
            generator_mode_control_mode_counts.get(generator_mode_control_mode, 0) + 1
        )
        skill_target_pool_control_mode_counts[skill_target_pool_control_mode] = (
            skill_target_pool_control_mode_counts.get(skill_target_pool_control_mode, 0) + 1
        )
        skill_holding_bucket_control_mode_counts[skill_holding_bucket_control_mode] = (
            skill_holding_bucket_control_mode_counts.get(skill_holding_bucket_control_mode, 0) + 1
        )
        skill_generator_mode_control_mode_counts[skill_generator_mode_control_mode] = (
            skill_generator_mode_control_mode_counts.get(skill_generator_mode_control_mode, 0) + 1
        )
        budget_action = normalize_text(task.get("feedback_budget_action"))
        if budget_action:
            budget_action_counts[budget_action] = budget_action_counts.get(budget_action, 0) + 1
        if bool(task.get("feedback_execution_optimization_queue")):
            execution_optimization_queue_count += 1
        if bool(task.get("feedback_small_budget_observe")):
            small_budget_observe_count += 1
        if bool(task.get("feedback_prioritize_scale")):
            prioritize_scale_count += 1
        if bool(task.get("feedback_cool_or_freeze")):
            cool_or_freeze_count += 1
        if control_mode == "cooldown":
            cooldown_task_count += 1
        if bool(task.get("feedback_generation_limited")):
            limited_task_count += 1
        if bool(task.get("feedback_control_relaxed")):
            relaxed_task_count += 1
        if control_mode in {"suppress", "freeze"} or bool(task.get("feedback_generation_blocked")):
            blocked_task_count += 1
            _append_unique(
                suppressed_families,
                task.get("feedback_family")
                or (task.get("feedback_family_candidates") or [None])[0],
            )
            _append_unique(suppressed_target_pools, task.get("target_pool_id"))
            _append_unique(suppressed_holding_buckets, task.get("holding_period_bucket"))
            _append_unique(suppressed_generator_modes, task.get("generator_mode"))

    return {
        "feedback_control_mode_counts": control_mode_counts,
        "feedback_legacy_control_mode_counts": legacy_control_mode_counts,
        "feedback_skill_control_mode_counts": skill_control_mode_counts,
        "feedback_target_pool_control_mode_counts": target_pool_control_mode_counts,
        "feedback_holding_bucket_control_mode_counts": holding_bucket_control_mode_counts,
        "feedback_generator_mode_control_mode_counts": generator_mode_control_mode_counts,
        "feedback_skill_target_pool_control_mode_counts": skill_target_pool_control_mode_counts,
        "feedback_skill_holding_bucket_control_mode_counts": skill_holding_bucket_control_mode_counts,
        "feedback_skill_generator_mode_control_mode_counts": (
            skill_generator_mode_control_mode_counts
        ),
        "feedback_cooldown_task_count": cooldown_task_count,
        "feedback_limited_task_count": limited_task_count,
        "feedback_relaxed_task_count": relaxed_task_count,
        "feedback_blocked_task_count": blocked_task_count,
        "feedback_budget_action_counts": budget_action_counts,
        "feedback_execution_optimization_queue_count": execution_optimization_queue_count,
        "feedback_small_budget_observe_count": small_budget_observe_count,
        "feedback_prioritize_scale_count": prioritize_scale_count,
        "feedback_cool_or_freeze_count": cool_or_freeze_count,
        "suppressed_families": suppressed_families,
        "suppressed_target_pools": suppressed_target_pools,
        "suppressed_holding_buckets": suppressed_holding_buckets,
        "suppressed_generator_modes": suppressed_generator_modes,
    }


def collect_generator_mode_feedback_controls(
    snapshot_or_feedback: Any,
) -> dict[str, dict[str, Any]]:
    feedback_root = extract_feedback_root(snapshot_or_feedback)
    controls: dict[str, dict[str, Any]] = {}
    for family_name, raw_bucket in feedback_root.items():
        normalized_family = normalize_text(family_name) or "unknown"
        family_bucket = dict(raw_bucket or {})
        generator_scope = dict(family_bucket.get("generator_mode_feedback") or {})
        for mode_name, mode_bucket in generator_scope.items():
            normalized_mode = normalize_text(mode_name)
            if not normalized_mode:
                continue
            scope_control = _derive_scope_control(
                dict(mode_bucket or {}),
                scope_name="generator_mode",
            )
            incoming_severity = int(scope_control.get("severity") or 0)
            existing = dict(controls.get(normalized_mode) or {})
            existing_mode = normalize_text(existing.get("control_mode")) or "normal"
            existing_severity = CONTROL_MODE_SEVERITY.get(existing_mode, 0)
            merged_reasons: list[str] = []
            for reason in [*list(existing.get("control_reasons") or []), *list(scope_control.get("reasons") or [])]:
                token = str(reason or "").strip()
                if token and token not in merged_reasons:
                    merged_reasons.append(token)
            families: list[str] = []
            for value in [*list(existing.get("families") or []), normalized_family]:
                token = normalize_text(value)
                if token and token not in families:
                    families.append(token)
            winner_mode = existing_mode
            if incoming_severity >= existing_severity:
                winner_mode = normalize_text(scope_control.get("mode")) or winner_mode
            skill_scope_control = _derive_skill_scope_control(
                dict(mode_bucket or {}),
                scope_name="generator_mode",
            )
            controls[normalized_mode] = {
                "control_mode": winner_mode or "normal",
                "legacy_control_mode": winner_mode or "normal",
                "skill_control_mode": normalize_text(skill_scope_control.get("mode")) or "normal",
                "control_reasons": merged_reasons,
                "legacy_control_reasons": merged_reasons,
                "skill_control_reasons": list(skill_scope_control.get("reasons") or []),
                "families": families,
                "feedback_observed_count": int(existing.get("feedback_observed_count") or 0) + 1,
                "source": "lifecycle_feedback",
            }
    return controls


__all__ = [
    "CONTROL_MODE_SEVERITY",
    "LIFECYCLE_FEEDBACK_INPUT_CONTRACT_VERSION",
    "apply_feedback_controls_to_task",
    "FEEDBACK_METRIC_KEYS",
    "compute_budget_multiplier",
    "compute_failure_penalty_adjustment",
    "compute_priority_adjustment",
    "compute_skill_budget_multiplier",
    "compute_skill_failure_penalty_adjustment",
    "compute_skill_priority_adjustment",
    "collect_generator_mode_feedback_controls",
    "derive_target_pool_id",
    "extract_feedback_root",
    "extract_feedback_families",
    "extract_generator_mode",
    "extract_holding_bucket",
    "extract_target_pool_id",
    "is_relaxable_feedback_backlog_control",
    "normalize_feedback_input_contract",
    "normalize_text",
    "relax_feedback_control_for_research_task",
    "resolve_feedback_metrics",
    "resolve_task_feedback_metrics",
    "safe_float",
    "summarize_task_feedback_controls",
]

