"""Normalize feedback metrics and preserve the distinction between missing and zero values."""
from __future__ import annotations

from typing import Any


FEEDBACK_METRIC_KEYS = (
    "ema_submit_count",
    "paper_hit_ratio",
    "paper_skill_lcb",
    "paper_recent_skill_lcb",
    "paper_stability_gap",
    "paper_coverage_ratio",
    "execution_conversion_efficiency",
    "runtime_alert_pressure",
    "realized_turnover",
    "capacity_crowding",
    "zero_signal_ratio",
    "low_signal_ratio",
    "forward_window_coverage_ratio",
    "promotion_ready_ratio",
    "promotion_review_coverage_ratio",
    "evidence_debt_ratio",
    "gate_failure_rate",
    "trace_completeness_ratio",
    "admission_quality_objective",
    "high_precision_objective",
    "raw_validation_a_rate",
    "raw_validation_b_rate",
    "raw_validation_c_rate",
    "raw_validation_d_rate",
    "raw_validation_total_score_mean",
    "strict_incubation_ready_rate",
    "live_candidate_ready_rate",
)


_METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "ema_submit_count": (
        "ema_submit_count",
        "submit_count_ema",
        "avg_submit_count",
        "submit_count",
        "passed_count",
        "strategy_count",
    ),
    "paper_hit_ratio": (
        "paper_hit_ratio",
        "ema_paper_hit_ratio",
        "avg_paper_hit_ratio",
        "paper_hit_ratio_avg",
    ),
    "paper_skill_lcb": (
        "paper_skill_lcb",
        "paper_primary_skill_lcb",
        "paper_signal_skill_lcb",
        "primary_skill_lcb",
        "skill_lcb",
    ),
    "paper_recent_skill_lcb": (
        "paper_recent_skill_lcb",
        "paper_recent_primary_skill_lcb",
        "recent_primary_skill_lcb",
        "recent_skill_lcb",
    ),
    "paper_stability_gap": (
        "paper_stability_gap",
        "stability_gap",
    ),
    "paper_coverage_ratio": (
        "paper_coverage_ratio",
        "paper_signal_coverage_ratio",
        "coverage_ratio",
    ),
    "execution_conversion_efficiency": (
        "execution_conversion_efficiency",
        "audit_execution_conversion_efficiency",
        "paper_execution_conversion_efficiency",
        "execution_efficiency",
    ),
    "runtime_alert_pressure": (
        "runtime_alert_pressure",
        "ema_runtime_alert_pressure",
        "avg_runtime_alert_pressure",
        "runtime_pressure",
    ),
    "realized_turnover": (
        "realized_turnover",
        "ema_realized_turnover",
        "avg_realized_turnover",
        "turnover_rate",
        "turnover_proxy",
    ),
    "capacity_crowding": (
        "capacity_crowding",
        "ema_capacity_crowding",
        "avg_capacity_crowding",
        "adv_utilization",
    ),
    "zero_signal_ratio": (
        "zero_signal_ratio",
        "zero_signal_backlog_ratio",
    ),
    "low_signal_ratio": (
        "low_signal_ratio",
        "effective_signal_gap_ratio",
    ),
    "forward_window_coverage_ratio": (
        "forward_window_coverage_ratio",
        "observed_forward_window_ratio",
        "forward_coverage_ratio",
    ),
    "promotion_ready_ratio": (
        "promotion_ready_ratio",
        "ready_ratio",
    ),
    "promotion_review_coverage_ratio": (
        "promotion_review_coverage_ratio",
        "review_coverage_ratio",
    ),
    "evidence_debt_ratio": (
        "evidence_debt_ratio",
        "signal_evidence_debt_ratio",
    ),
    "gate_failure_rate": (
        "gate_failure_rate",
        "submission_gate_failure_rate",
        "gate_b_failure_rate",
    ),
    "trace_completeness_ratio": (
        "trace_completeness_ratio",
        "prediction_trace_completeness_ratio",
    ),
    "admission_quality_objective": (
        "admission_quality_objective",
        "bandit_admission_quality_objective",
    ),
    "high_precision_objective": (
        "high_precision_objective",
        "bandit_high_precision_objective",
    ),
    "raw_validation_a_rate": (
        "raw_validation_a_rate",
        "family_raw_a_rate",
    ),
    "raw_validation_b_rate": (
        "raw_validation_b_rate",
        "family_raw_b_rate",
    ),
    "raw_validation_c_rate": (
        "raw_validation_c_rate",
        "family_raw_c_rate",
    ),
    "raw_validation_d_rate": (
        "raw_validation_d_rate",
        "family_raw_d_rate",
    ),
    "raw_validation_total_score_mean": (
        "raw_validation_total_score_mean",
        "family_raw_validation_total_score_mean",
        "raw_total_score_mean",
    ),
    "strict_incubation_ready_rate": (
        "strict_incubation_ready_rate",
        "family_strict_incubation_ready_rate",
    ),
    "live_candidate_ready_rate": (
        "live_candidate_ready_rate",
        "family_live_candidate_ready_rate",
    ),
}


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return float(default)


def normalize_text(value: Any) -> str:
    return str(value or "").strip().lower()


def _coerce_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    try:
        return dict(value or {})
    except Exception:
        return {}


def extract_feedback_root(snapshot_or_feedback: Any) -> dict[str, Any]:
    payload = _coerce_mapping(snapshot_or_feedback)
    if any(
        key in payload for key in ("contract_version", "summary", "available", "reason")
    ):
        nested_feedback = payload.get("feedback")
        if isinstance(nested_feedback, dict):
            return extract_feedback_root(nested_feedback)
        return {}
    nested_contract = payload.get("lifecycle_feedback_input")
    if isinstance(nested_contract, dict):
        return extract_feedback_root(nested_contract)
    nested_budget_feedback = payload.get("budget_feedback")
    if isinstance(nested_budget_feedback, dict):
        return extract_feedback_root(nested_budget_feedback)
    nested = payload.get("family_gate_feedback")
    if isinstance(nested, dict):
        return extract_feedback_root(nested)
    return payload


def _metric_value(bucket: dict[str, Any], metric: str) -> float | None:
    if not isinstance(bucket, dict):
        return None
    for key in _METRIC_ALIASES.get(metric, (metric,)):
        if bucket.get(key) is not None:
            return safe_float(bucket.get(key))
    return None


def _metric_present(bucket: dict[str, Any], metric: str) -> bool:
    if not isinstance(bucket, dict):
        return False
    return any(bucket.get(key) is not None for key in _METRIC_ALIASES.get(metric, (metric,)))


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except Exception:
        return int(default)


def _truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    token = normalize_text(value)
    return token in {"1", "true", "yes", "active", "on", "cooldown", "suppress", "freeze"}


def _clamp(value: float, lower: float, upper: float) -> float:
    return min(max(float(value), lower), upper)
