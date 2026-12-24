"""Combine evidence and limits across family, pool, generator and holding scopes."""
from __future__ import annotations

from typing import Any

from .inputs import (
    FEEDBACK_METRIC_KEYS,
    _metric_present,
    _metric_value,
    _safe_int,
    extract_feedback_root,
    normalize_text,
    safe_float,
)
from .scoring import (
    _apply_control_mode_caps,
    compute_budget_multiplier,
    compute_failure_penalty_adjustment,
    compute_priority_adjustment,
    compute_skill_budget_multiplier,
    compute_skill_failure_penalty_adjustment,
    compute_skill_priority_adjustment,
)
from .controls import (
    CONTROL_MODE_SEVERITY,
    _classify_dual_axis_budget_action,
    _derive_scope_control,
    _derive_skill_scope_control,
    _stronger_control_mode,
)
from .scopes import (
    derive_target_pool_id,
    extract_feedback_families,
    extract_generator_mode,
    extract_holding_bucket,
)


def _resolve_bucket(feedback_root: dict[str, Any], family: str) -> dict[str, Any]:
    return dict(feedback_root.get(normalize_text(family)) or {})


def _scope_bucket(family_bucket: dict[str, Any], scope_name: str, scope_key: str | None) -> dict[str, Any]:
    if not scope_key:
        return {}
    raw_scope = family_bucket.get(scope_name)
    if not isinstance(raw_scope, dict):
        return {}
    return dict(raw_scope.get(normalize_text(scope_key)) or raw_scope.get(str(scope_key).strip()) or {})


def resolve_feedback_metrics(
    snapshot_or_feedback: Any,
    *,
    family: str,
    target_pool_id: str | None = None,
    holding_bucket: str | None = None,
    generator_mode: str | None = None,
) -> dict[str, Any]:
    feedback_root = extract_feedback_root(snapshot_or_feedback)
    family_bucket = _resolve_bucket(feedback_root, family)
    target_pool_bucket = _scope_bucket(family_bucket, "target_pool_feedback", target_pool_id)
    holding_bucket_bucket = _scope_bucket(
        family_bucket,
        "holding_bucket_feedback",
        holding_bucket,
    )
    generator_bucket = _scope_bucket(family_bucket, "generator_mode_feedback", generator_mode)
    scopes = (
        (family_bucket, 1.0),
        (target_pool_bucket, 0.8),
        (holding_bucket_bucket, 0.72),
        (generator_bucket, 0.65),
    )
    family_control = _derive_scope_control(family_bucket, scope_name="family")
    target_pool_control = _derive_scope_control(target_pool_bucket, scope_name="target_pool")
    holding_bucket_control = _derive_scope_control(
        holding_bucket_bucket,
        scope_name="holding_bucket",
    )
    generator_mode_control = _derive_scope_control(generator_bucket, scope_name="generator_mode")
    legacy_scope_controls = (
        family_control,
        target_pool_control,
        holding_bucket_control,
        generator_mode_control,
    )
    skill_family_control = _derive_skill_scope_control(family_bucket, scope_name="family")
    skill_target_pool_control = _derive_skill_scope_control(
        target_pool_bucket,
        scope_name="target_pool",
    )
    skill_holding_bucket_control = _derive_skill_scope_control(
        holding_bucket_bucket,
        scope_name="holding_bucket",
    )
    skill_generator_mode_control = _derive_skill_scope_control(
        generator_bucket,
        scope_name="generator_mode",
    )
    skill_scope_controls = (
        skill_family_control,
        skill_target_pool_control,
        skill_holding_bucket_control,
        skill_generator_mode_control,
    )
    resolved: dict[str, Any] = {
        "family": normalize_text(family) or "unknown",
        "target_pool_id": str(target_pool_id or "").strip() or None,
        "holding_bucket": normalize_text(holding_bucket) or None,
        "generator_mode": normalize_text(generator_mode) or None,
        "family_feedback_available": bool(family_bucket),
        "target_pool_feedback_available": bool(target_pool_bucket),
        "holding_bucket_feedback_available": bool(holding_bucket_bucket),
        "generator_mode_feedback_available": bool(generator_bucket),
    }
    defaults = {
        "ema_submit_count": 0.0,
        "paper_hit_ratio": 0.5,
        "paper_skill_lcb": 0.0,
        "paper_recent_skill_lcb": 0.0,
        "paper_stability_gap": 0.0,
        "paper_coverage_ratio": 1.0,
        "execution_conversion_efficiency": 0.0,
        "runtime_alert_pressure": 0.0,
        "realized_turnover": 0.0,
        "capacity_crowding": 0.0,
        "zero_signal_ratio": 0.0,
        "low_signal_ratio": 0.0,
        "forward_window_coverage_ratio": 1.0,
        "promotion_ready_ratio": 1.0,
        "promotion_review_coverage_ratio": 1.0,
        "evidence_debt_ratio": 0.0,
        "gate_failure_rate": 0.0,
        "trace_completeness_ratio": 1.0,
        "admission_quality_objective": 0.0,
        "high_precision_objective": 0.0,
        "raw_validation_a_rate": 0.0,
        "raw_validation_b_rate": 0.0,
        "raw_validation_c_rate": 0.0,
        "raw_validation_d_rate": 0.0,
        "raw_validation_total_score_mean": 0.0,
        "strict_incubation_ready_rate": 0.0,
        "live_candidate_ready_rate": 0.0,
    }
    for metric in FEEDBACK_METRIC_KEYS:
        weighted_total = 0.0
        total_weight = 0.0
        for bucket, weight in scopes:
            value = _metric_value(bucket, metric)
            if value is None:
                continue
            weighted_total += value * weight
            total_weight += weight
        resolved[metric] = round(weighted_total / total_weight, 4) if total_weight else defaults[metric]
    execution_conversion_efficiency_available = any(
        _metric_present(bucket, "execution_conversion_efficiency") for bucket, _weight in scopes
    )
    resolved["execution_conversion_efficiency_available"] = execution_conversion_efficiency_available
    legacy_budget_multiplier = compute_budget_multiplier(resolved)
    legacy_priority_adjustment = compute_priority_adjustment(resolved)
    legacy_failure_penalty_adjustment = compute_failure_penalty_adjustment(resolved)
    skill_budget_multiplier = compute_skill_budget_multiplier(resolved)
    skill_priority_adjustment = compute_skill_priority_adjustment(resolved)
    skill_failure_penalty_adjustment = compute_skill_failure_penalty_adjustment(resolved)
    highest_control = max(legacy_scope_controls, key=lambda item: int(item.get("severity") or 0))
    skill_highest_control = max(skill_scope_controls, key=lambda item: int(item.get("severity") or 0))
    control_reasons: list[str] = []
    for scope_control in legacy_scope_controls:
        for reason in list(scope_control.get("reasons") or []):
            if reason not in control_reasons:
                control_reasons.append(reason)
    skill_control_reasons: list[str] = []
    for scope_control in skill_scope_controls:
        for reason in list(scope_control.get("reasons") or []):
            if reason not in skill_control_reasons:
                skill_control_reasons.append(reason)
    legacy_control_mode = highest_control.get("mode") or "normal"
    skill_control_mode = skill_highest_control.get("mode") or "normal"
    dual_axis_action = _classify_dual_axis_budget_action(resolved)
    if bool(dual_axis_action.get("applied")):
        budget_floor = dual_axis_action.get("budget_multiplier_floor")
        budget_cap = dual_axis_action.get("budget_multiplier_cap")
        priority_delta = safe_float(dual_axis_action.get("priority_adjustment_delta"), 0.0)
        failure_penalty_delta = safe_float(
            dual_axis_action.get("failure_penalty_delta"),
            0.0,
        )
        if budget_floor is not None:
            legacy_budget_multiplier = max(legacy_budget_multiplier, float(budget_floor))
            skill_budget_multiplier = max(skill_budget_multiplier, float(budget_floor))
        if budget_cap is not None:
            legacy_budget_multiplier = min(legacy_budget_multiplier, float(budget_cap))
            skill_budget_multiplier = min(skill_budget_multiplier, float(budget_cap))
        legacy_priority_adjustment += priority_delta
        skill_priority_adjustment += priority_delta
        legacy_failure_penalty_adjustment += failure_penalty_delta
        skill_failure_penalty_adjustment += failure_penalty_delta
        control_floor = dual_axis_action.get("control_mode_floor")
        legacy_control_mode = _stronger_control_mode(legacy_control_mode, control_floor)
        skill_control_mode = _stronger_control_mode(skill_control_mode, control_floor)
        reason_code = str(dual_axis_action.get("reason_code") or "").strip()
        if reason_code and reason_code not in control_reasons:
            control_reasons.append(reason_code)
        if reason_code and reason_code not in skill_control_reasons:
            skill_control_reasons.append(reason_code)
    (
        legacy_budget_multiplier,
        legacy_priority_adjustment,
        legacy_failure_penalty_adjustment,
    ) = _apply_control_mode_caps(
        control_mode=legacy_control_mode,
        budget_multiplier=legacy_budget_multiplier,
        priority_adjustment=legacy_priority_adjustment,
        failure_penalty_adjustment=legacy_failure_penalty_adjustment,
    )
    (
        skill_budget_multiplier,
        skill_priority_adjustment,
        skill_failure_penalty_adjustment,
    ) = _apply_control_mode_caps(
        control_mode=skill_control_mode,
        budget_multiplier=skill_budget_multiplier,
        priority_adjustment=skill_priority_adjustment,
        failure_penalty_adjustment=skill_failure_penalty_adjustment,
    )
    resolved["family_control_mode"] = family_control.get("mode")
    resolved["target_pool_control_mode"] = target_pool_control.get("mode")
    resolved["holding_bucket_control_mode"] = holding_bucket_control.get("mode")
    resolved["generator_mode_control_mode"] = generator_mode_control.get("mode")
    resolved["legacy_family_control_mode"] = family_control.get("mode")
    resolved["legacy_target_pool_control_mode"] = target_pool_control.get("mode")
    resolved["legacy_holding_bucket_control_mode"] = holding_bucket_control.get("mode")
    resolved["legacy_generator_mode_control_mode"] = generator_mode_control.get("mode")
    resolved["skill_family_control_mode"] = skill_family_control.get("mode")
    resolved["skill_target_pool_control_mode"] = skill_target_pool_control.get("mode")
    resolved["skill_holding_bucket_control_mode"] = skill_holding_bucket_control.get("mode")
    resolved["skill_generator_mode_control_mode"] = skill_generator_mode_control.get("mode")
    resolved["legacy_control_mode"] = legacy_control_mode
    resolved["skill_control_mode"] = skill_control_mode
    resolved["control_mode"] = legacy_control_mode
    resolved["effective_feedback_signal"] = (
        "prediction_execution_dual_axis"
        if bool(dual_axis_action.get("applied"))
        else "legacy_paper_hit_ratio"
    )
    resolved["cooldown_active"] = bool(
        CONTROL_MODE_SEVERITY.get(legacy_control_mode, 0) >= 1
    )
    resolved["suppressed"] = bool(CONTROL_MODE_SEVERITY.get(legacy_control_mode, 0) >= 2)
    resolved["family_freeze_active"] = bool(family_control.get("freeze_active"))
    resolved["target_pool_freeze_active"] = bool(target_pool_control.get("freeze_active"))
    resolved["holding_bucket_freeze_active"] = bool(holding_bucket_control.get("freeze_active"))
    resolved["generator_mode_freeze_active"] = bool(generator_mode_control.get("freeze_active"))
    resolved["legacy_cooldown_active"] = bool(
        CONTROL_MODE_SEVERITY.get(legacy_control_mode, 0) >= 1
    )
    resolved["legacy_suppressed"] = bool(
        CONTROL_MODE_SEVERITY.get(legacy_control_mode, 0) >= 2
    )
    resolved["legacy_family_freeze_active"] = bool(family_control.get("freeze_active"))
    resolved["legacy_target_pool_freeze_active"] = bool(target_pool_control.get("freeze_active"))
    resolved["legacy_holding_bucket_freeze_active"] = bool(holding_bucket_control.get("freeze_active"))
    resolved["legacy_generator_mode_freeze_active"] = bool(generator_mode_control.get("freeze_active"))
    resolved["skill_cooldown_active"] = bool(
        CONTROL_MODE_SEVERITY.get(skill_control_mode, 0) >= 1
    )
    resolved["skill_suppressed"] = bool(
        CONTROL_MODE_SEVERITY.get(skill_control_mode, 0) >= 2
    )
    resolved["skill_family_freeze_active"] = bool(skill_family_control.get("freeze_active"))
    resolved["skill_target_pool_freeze_active"] = bool(skill_target_pool_control.get("freeze_active"))
    resolved["skill_holding_bucket_freeze_active"] = bool(
        skill_holding_bucket_control.get("freeze_active")
    )
    resolved["skill_generator_mode_freeze_active"] = bool(
        skill_generator_mode_control.get("freeze_active")
    )
    resolved["control_reasons"] = control_reasons
    resolved["legacy_control_reasons"] = control_reasons
    resolved["skill_control_reasons"] = skill_control_reasons
    resolved["budget_action_applied"] = bool(dual_axis_action.get("applied"))
    resolved["budget_feedback_action"] = dual_axis_action.get("action")
    resolved["prediction_axis"] = dual_axis_action.get("prediction_axis")
    resolved["execution_axis"] = dual_axis_action.get("execution_axis")
    resolved["retain_family"] = bool(dual_axis_action.get("retain_family"))
    resolved["reduce_budget"] = bool(dual_axis_action.get("reduce_budget"))
    resolved["execution_optimization_queue"] = bool(
        dual_axis_action.get("execution_optimization_queue")
    )
    resolved["small_budget_observe"] = bool(dual_axis_action.get("small_budget_observe"))
    resolved["prioritize_scale"] = bool(dual_axis_action.get("prioritize_scale"))
    resolved["cool_or_freeze"] = bool(dual_axis_action.get("cool_or_freeze"))
    resolved["no_expansion"] = bool(dual_axis_action.get("no_expansion"))
    resolved["budget_action_control_mode_floor"] = dual_axis_action.get("control_mode_floor")
    resolved["budget_multiplier"] = legacy_budget_multiplier
    resolved["priority_adjustment"] = legacy_priority_adjustment
    resolved["failure_penalty_adjustment"] = legacy_failure_penalty_adjustment
    resolved["legacy_budget_multiplier"] = legacy_budget_multiplier
    resolved["legacy_priority_adjustment"] = legacy_priority_adjustment
    resolved["legacy_failure_penalty_adjustment"] = legacy_failure_penalty_adjustment
    resolved["skill_budget_multiplier"] = skill_budget_multiplier
    resolved["skill_priority_adjustment"] = skill_priority_adjustment
    resolved["skill_failure_penalty_adjustment"] = skill_failure_penalty_adjustment
    resolved["promotion_review_count"] = max(
        _safe_int(family_bucket.get("promotion_review_count")),
        _safe_int(target_pool_bucket.get("promotion_review_count")),
        _safe_int(holding_bucket_bucket.get("promotion_review_count")),
        _safe_int(generator_bucket.get("promotion_review_count")),
    )
    resolved["promotion_review_status"] = (
        normalize_text(generator_bucket.get("promotion_review_status"))
        or normalize_text(holding_bucket_bucket.get("promotion_review_status"))
        or normalize_text(target_pool_bucket.get("promotion_review_status"))
        or normalize_text(family_bucket.get("promotion_review_status"))
        or None
    )
    resolved["promotion_review_recommendation"] = (
        normalize_text(generator_bucket.get("promotion_review_recommendation"))
        or normalize_text(holding_bucket_bucket.get("promotion_review_recommendation"))
        or normalize_text(target_pool_bucket.get("promotion_review_recommendation"))
        or normalize_text(family_bucket.get("promotion_review_recommendation"))
        or None
    )
    resolved["promotion_review_score"] = round(
        max(
            safe_float(family_bucket.get("promotion_review_score"), 0.0),
            safe_float(target_pool_bucket.get("promotion_review_score"), 0.0),
            safe_float(holding_bucket_bucket.get("promotion_review_score"), 0.0),
            safe_float(generator_bucket.get("promotion_review_score"), 0.0),
        ),
        4,
    )
    high_precision_failure_reasons: list[str] = []
    if safe_float(resolved.get("realized_turnover"), 0.0) > 0.8:
        high_precision_failure_reasons.append("overtrading")
    if (
        safe_float(resolved.get("paper_recent_skill_lcb"), safe_float(resolved.get("paper_skill_lcb"), 0.0)) < 0.0
        and safe_float(resolved.get("paper_skill_lcb"), 0.0) > 0.0
    ):
        high_precision_failure_reasons.append("regime_mismatch")
    if (
        safe_float(resolved.get("execution_conversion_efficiency"), 0.0) < 0.12
        or safe_float(resolved.get("capacity_crowding"), 0.0) > 0.45
    ):
        high_precision_failure_reasons.append("cost_fragility")
    if (
        safe_float(resolved.get("admission_quality_objective"), 0.0) < 0.35
        and safe_float(resolved.get("trace_completeness_ratio"), 1.0) < 0.6
    ):
        high_precision_failure_reasons.append("weak_failure_mode")
    resolved["high_precision_failure_reasons"] = high_precision_failure_reasons
    return resolved

def resolve_task_feedback_metrics(
    snapshot_or_feedback: Any,
    *,
    task: dict[str, Any] | None,
) -> dict[str, Any]:
    payload = dict(task or {})
    family_candidates = extract_feedback_families(payload)
    target_pool_id = derive_target_pool_id(payload)
    holding_bucket = extract_holding_bucket(payload)
    generator_mode = extract_generator_mode(payload)
    if not family_candidates:
        family_candidates = ["unknown"]

    resolved_candidates = [
        resolve_feedback_metrics(
            snapshot_or_feedback,
            family=family,
            target_pool_id=target_pool_id,
            holding_bucket=holding_bucket,
            generator_mode=generator_mode,
        )
        for family in family_candidates
    ]
    resolved_candidates.sort(
        key=lambda item: (
            CONTROL_MODE_SEVERITY.get(normalize_text(item.get("control_mode")), 0),
            -safe_float(item.get("budget_multiplier"), 1.0),
            -safe_float(item.get("priority_adjustment"), 0.0),
            str(item.get("family") or ""),
        ),
        reverse=True,
    )
    selected = dict(resolved_candidates[0] or {})
    selected["family_candidates"] = list(family_candidates)
    selected["holding_bucket"] = selected.get("holding_bucket") or holding_bucket
    selected["family_control_modes"] = {
        str(item.get("family") or "unknown"): str(item.get("control_mode") or "normal")
        for item in resolved_candidates
    }
    return selected
