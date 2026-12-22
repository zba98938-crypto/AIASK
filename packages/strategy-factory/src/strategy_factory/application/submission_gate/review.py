"""Derive validation grades, review blockers and target risk reasons."""

from __future__ import annotations

import math
from typing import Any, Optional

from ...domain.targets import (
    _extract_target_codes_from_payload,
    _resolve_validation_focus_layer,
)
from ..quality_reporting import safe_metric_value
from .normalize import (
    _normalize_text,
    _resolve_semantic_runtime_context,
    _strategy_payload_value,
)
from .policy import (
    _NON_PROMOTABLE_REVIEW_DECISIONS,
    _NON_PROMOTABLE_REVIEW_RECOMMENDATIONS,
    _NON_PROMOTABLE_VALIDATION_GRADES,
    _TARGET_ONLY_VALIDATION_FOCUSES,
    _TRADE_AWARE_VALIDATION_GRADE_FAMILIES,
    _TRADE_PRIMARY_PROFILES,
)
from .statistical import _optional_metric_value
from .thresholds import _review_gate_thresholds


def _committee_review_snapshot(strategy: dict) -> dict[str, Any]:
    payload = dict(strategy or {})
    params = dict(payload.get("params") or {})
    candidate_provenance = dict(
        _strategy_payload_value(payload, "candidate_provenance") or payload.get("candidate_provenance") or {}
    )
    summary = dict(_strategy_payload_value(payload, "quality_summary") or payload.get("quality_summary") or {})
    review_report = dict(
        _strategy_payload_value(payload, "quality_report")
        or payload.get("quality_report")
        or payload.get("review_report")
        or {}
    )
    return dict(
        payload.get("committee_review")
        or params.get("committee_review")
        or candidate_provenance.get("committee_review")
        or review_report.get("committee_review")
        or summary.get("committee_review")
        or {}
    )


def _derive_trade_aware_validation_grade(
    strategy: dict,
    gate: Optional[dict[str, Any]],
    *,
    raw_validation_grade: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    grade = str(raw_validation_grade or "").strip().upper() or None
    if grade != "D":
        return grade, None
    payload = dict(strategy or {})
    strategy_profile = dict(
        _strategy_payload_value(payload, "strategy_profile") or payload.get("strategy_profile") or {}
    )
    candidate_provenance = dict(
        _strategy_payload_value(payload, "candidate_provenance") or payload.get("candidate_provenance") or {}
    )
    task_preference = dict(gate or {}).get("task_preference") if isinstance(gate, dict) else {}
    preferred_strategy_types = list(dict(task_preference or {}).get("preferred_strategy_types") or [])
    strategy_type = (
        str(
            payload.get("strategy_type")
            or _strategy_payload_value(payload, "candidate_family")
            or candidate_provenance.get("candidate_family")
            or strategy_profile.get("strategy_family")
            or (preferred_strategy_types[0] if preferred_strategy_types else "")
            or ""
        )
        .strip()
        .lower()
    )
    if strategy_type not in _TRADE_AWARE_VALIDATION_GRADE_FAMILIES:
        return grade, None
    normalized_gate = dict(gate or {})
    profile_name = str(normalized_gate.get("profile") or "").strip().lower()
    validation_focus = (
        str(
            normalized_gate.get("validation_focus")
            or dict(payload.get("params") or {}).get("validation_focus")
            or dict(dict(payload.get("params") or {}).get("validation_profile") or {}).get("validation_focus")
            or dict(payload.get("research_task") or {}).get("validation_focus")
            or ""
        )
        .strip()
        .lower()
    )
    if profile_name not in _TRADE_PRIMARY_PROFILES:
        return grade, None
    if validation_focus not in _TARGET_ONLY_VALIDATION_FOCUSES:
        return grade, None

    trade_density = safe_metric_value(normalized_gate, "trade_density")
    post_cost_sharpe = safe_metric_value(normalized_gate, "post_cost_sharpe")
    target_layer_oos_return = safe_metric_value(normalized_gate, "target_layer_oos_return")
    trade_stability = safe_metric_value(normalized_gate, "parameter_perturbation_trade_stability")
    dsr = safe_metric_value(normalized_gate, "deflated_sharpe_ratio")
    pbo = safe_metric_value(normalized_gate, "pbo")
    rc_pvalue = safe_metric_value(normalized_gate, "white_reality_check_pvalue")
    spa_pvalue = safe_metric_value(normalized_gate, "hansen_spa_pvalue")

    if trade_density <= 0 or trade_density > 1.2:
        return grade, None

    evidence_score = 0.0
    if trade_density <= 1.0:
        evidence_score += 2.0
    elif trade_density <= 1.2:
        evidence_score += 1.0
    if post_cost_sharpe >= 1.0:
        evidence_score += 2.0
    elif post_cost_sharpe >= 0.8:
        evidence_score += 1.0
    if target_layer_oos_return >= 0.18:
        evidence_score += 1.5
    elif target_layer_oos_return >= 0.08:
        evidence_score += 1.0
    if trade_stability >= 0.5:
        evidence_score += 1.0
    elif trade_stability >= 0.25:
        evidence_score += 0.5
    if dsr >= 0.1:
        evidence_score += 1.0
    elif dsr >= 0.03:
        evidence_score += 0.5
    if pbo <= 0.7:
        evidence_score += 1.0
    elif pbo <= 0.85:
        evidence_score += 0.5
    if rc_pvalue <= 0.2 and spa_pvalue <= 0.2:
        evidence_score += 0.5

    if evidence_score < 5.0:
        return grade, None
    return "C", f"trade_aware_validation_grade_upgrade:{strategy_type}:score={evidence_score:.2f}"


def _minimum_grade_for_admission(admission_level: str) -> str:
    if str(admission_level or "").strip().lower() == "research":
        return ""
    try:
        from strategy_factory.application._runtime_toggles import (
            strategy_factory_min_validation_grade,
        )

        return strategy_factory_min_validation_grade()
    except Exception:
        return "S"


def _validation_grade_meets_minimum(grade: str, minimum: str) -> bool:
    if not minimum:
        return True
    try:
        from strategy_factory.application._runtime_toggles import (
            validation_grade_at_least,
        )

        return validation_grade_at_least(grade, minimum)
    except Exception:
        order = {"D": 0, "C": 1, "B": 2, "A": 3, "S": 4, "SS": 5, "SSS": 6}
        min_grade = str(minimum or "").strip().upper()
        if min_grade not in order:
            return True
        return order.get(str(grade or "").strip().upper(), -1) >= order[min_grade]


def _resolve_admission_review_context(
    strategy: dict,
    *,
    validation_report: Optional[dict] = None,
    gate: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    payload = dict(strategy or {})
    params = dict(payload.get("params") or {})
    quality_summary = dict(
        _strategy_payload_value(payload, "quality_summary") or payload.get("quality_summary") or {}
    )
    review_report = dict(
        _strategy_payload_value(payload, "quality_report")
        or payload.get("quality_report")
        or payload.get("review_report")
        or {}
    )
    committee_review = _committee_review_snapshot(payload)
    validation = dict(validation_report or {})
    rating = dict(validation.get("rating") or {})
    trade_quality_adjustment = dict(validation.get("trade_quality_adjustment") or {})
    validation_profile = dict(validation.get("validation_profile") or {})
    reported_validation_grade = (
        str(
            rating.get("grade")
            or _strategy_payload_value(payload, "validation_grade")
            or quality_summary.get("validation_grade")
            or dict(review_report.get("summary") or {}).get("validation_grade")
            or ""
        )
        .strip()
        .upper()
        or None
    )
    baseline_validation_grade = (
        str(rating.get("base_grade") or reported_validation_grade or "").strip().upper() or None
    )
    raw_validation_grade = reported_validation_grade
    validation_grade, validation_grade_adjustment_reason = _derive_trade_aware_validation_grade(
        payload,
        gate,
        raw_validation_grade=raw_validation_grade,
    )
    if not validation_grade_adjustment_reason and bool(trade_quality_adjustment.get("applied")):
        validation_grade_adjustment_reason = (
            str(trade_quality_adjustment.get("adjustment_reason") or "").strip() or None
        )
    committee_decision = (
        _normalize_text(
            committee_review.get("decision")
            or _strategy_payload_value(payload, "promotion_review_recommendation")
            or payload.get("promotion_review_recommendation")
        )
        or None
    )
    committee_final_score = committee_review.get("final_score")
    try:
        committee_final_score = None if committee_final_score is None else round(float(committee_final_score), 4)
    except Exception:
        committee_final_score = None
    promotion_review_score = (
        _strategy_payload_value(payload, "promotion_review_score")
        or quality_summary.get("promotion_review_score")
        or payload.get("promotion_review_score")
    )
    try:
        promotion_review_score = (
            None if promotion_review_score is None else round(float(promotion_review_score), 4)
        )
    except Exception:
        promotion_review_score = None
    accept_blockers = [
        str(item or "").strip()
        for item in list(committee_review.get("accept_blockers") or [])
        if str(item or "").strip()
    ]
    validation_focus = (
        str(
            dict(gate or {}).get("validation_focus")
            or dict(params.get("validation_profile") or {}).get("validation_focus")
            or dict(params.get("research_task") or {}).get("validation_focus")
            or validation_profile.get("validation_focus")
            or ""
        )
        .strip()
        .lower()
        or None
    )
    return {
        "validation_grade": validation_grade,
        "raw_validation_grade": raw_validation_grade,
        "validation_baseline_grade": baseline_validation_grade,
        "effective_validation_grade": validation_grade,
        "validation_grade_adjustment_reason": validation_grade_adjustment_reason,
        "validation_focus": validation_focus,
        "validation_focus_layer": _resolve_validation_focus_layer(validation_focus or ""),
        "committee_decision": committee_decision,
        "committee_final_score": committee_final_score,
        "promotion_review_score": promotion_review_score,
        "accept_blockers": accept_blockers,
    }


def _review_stage_blockers(
    strategy: dict,
    *,
    admission_level: str,
    validation_report: Optional[dict] = None,
    gate: Optional[dict[str, Any]] = None,
) -> tuple[list[str], dict[str, Any]]:
    semantic_runtime_context = _resolve_semantic_runtime_context(strategy, gate=gate)
    if admission_level == "research":
        context = _resolve_admission_review_context(strategy, validation_report=validation_report, gate=gate)
        context.update(semantic_runtime_context)
        return [], context
    context = _resolve_admission_review_context(strategy, validation_report=validation_report, gate=gate)
    context.update(semantic_runtime_context)
    thresholds = _review_gate_thresholds(admission_level)
    blockers: list[str] = []
    validation_grade = str(context.get("validation_grade") or "").strip().upper()
    committee_decision = _normalize_text(context.get("committee_decision"))
    committee_final_score = context.get("committee_final_score")
    promotion_review_score = context.get("promotion_review_score")
    accept_blockers = list(context.get("accept_blockers") or [])

    if validation_grade in _NON_PROMOTABLE_VALIDATION_GRADES:
        blockers.append(f"validation_grade_{validation_grade.lower()}_not_allowed_for_{admission_level}")
    minimum_validation_grade = _minimum_grade_for_admission(admission_level)
    context["minimum_validation_grade"] = minimum_validation_grade or None
    context["minimum_validation_grade_met"] = _validation_grade_meets_minimum(
        validation_grade,
        minimum_validation_grade,
    )
    if minimum_validation_grade and not context["minimum_validation_grade_met"]:
        blockers.append(
            f"validation_grade_{validation_grade.lower() or 'unknown'}_below_minimum_{minimum_validation_grade.lower()}_for_{admission_level}"
        )
    if (
        committee_decision in _NON_PROMOTABLE_REVIEW_DECISIONS
        or committee_decision in _NON_PROMOTABLE_REVIEW_RECOMMENDATIONS
    ):
        blockers.append(f"committee_review_{committee_decision}_not_allowed_for_{admission_level}")
    if committee_final_score is not None and committee_final_score < thresholds["committee_final_score_min"]:
        blockers.append(
            f"committee_final_score {committee_final_score:.3f} < {thresholds['committee_final_score_min']:.3f}"
        )
    if promotion_review_score is not None and promotion_review_score < thresholds["promotion_review_score_min"]:
        blockers.append(
            f"promotion_review_score {promotion_review_score:.3f} < {thresholds['promotion_review_score_min']:.3f}"
        )
    if accept_blockers:
        blockers.extend(f"committee_accept_blocker:{item}" for item in accept_blockers)
    semantic_contract_missing_fields = list(context.get("semantic_contract_missing_fields") or [])
    if semantic_contract_missing_fields:
        blockers.append("final_strategy_missing_semantic_contract")
    if not bool(context.get("semantic_runtime_match", True)):
        blockers.append("runtime_family_semantic_mismatch")
    if bool(context.get("proxy_runtime_used")):
        blockers.append("proxy_runtime_not_allowed_for_formal_incubation")
    if bool(context.get("default_profile_not_allowed")):
        blockers.append("default_profile_not_allowed_for_single_name_runtime")
    if bool(context.get("diagnostic_only")):
        blockers.append(f"diagnostic_only_not_allowed_for_{admission_level}")
    if str(context.get("execution_readiness_tier") or "").strip().lower() not in {"", "formal_runtime_ready"}:
        blockers.append(f"execution_readiness_tier:{context.get('execution_readiness_tier')}")
    return blockers, context


def _target_risk_binding_reasons(
    strategy: dict, risk_report: Optional[dict], backtest_metrics: Optional[dict] = None
) -> list[str]:
    """New target risk evidence is binding for every admission profile."""
    risk = dict(risk_report or {})
    binding = dict(risk.get("target_risk_binding") or {})
    if not binding:
        # Historical reports have no target contract. Preserve compatibility;
        # absence of this new contract must not be described as verified risk.
        return []
    reasons = []
    target_codes = set(_extract_target_codes_from_payload(strategy))
    if binding.get("status") != "measured":
        reasons.append(str(binding.get("reason") or "target_risk_binding_unavailable"))
    if (
        binding.get("scope") != "actual_target_portfolio"
        or not target_codes
        or set(binding.get("target_codes") or []) != target_codes
        or set(binding.get("used_target_codes") or []) != target_codes
    ):
        reasons.append("target_risk_target_mismatch")
    if set(dict(binding.get("allocation_weights") or {})) != target_codes:
        reasons.append("target_risk_allocation_mismatch")
    outcome = dict(strategy.get("backtest_outcome") or {})
    metrics = dict(backtest_metrics if backtest_metrics is not None else strategy.get("backtest_metrics") or {})
    candidate_params = dict(strategy.get("params") or {})
    expected_hash = (
        strategy.get("tested_object_hash")
        or candidate_params.get("tested_object_hash")
        or outcome.get("tested_object_hash")
    )
    if not expected_hash or binding.get("tested_object_hash") != expected_hash:
        reasons.append("target_risk_tested_object_mismatch")
    target_metrics = dict((dict(outcome.get("layers") or {}).get("target") or {}).get("metrics") or {})
    expected_weights = dict(target_metrics.get("allocation_weights") or metrics.get("allocation_weights") or {})
    primary = (
        outcome.get("primary_validation_layer")
        or outcome.get("primary_layer")
        or metrics.get("primary_validation_layer")
    )
    if not expected_weights and len(target_codes) == 1 and primary == "target":
        expected_weights = {next(iter(target_codes)): 1.0}
    try:
        actual_weights = dict(binding.get("allocation_weights") or {})
        if set(expected_weights) != target_codes or any(
            not math.isfinite(float(actual_weights[code]))
            or not math.isclose(
                float(actual_weights[code]), float(expected_weights[code]), rel_tol=1e-9, abs_tol=1e-9
            )
            for code in target_codes
        ):
            reasons.append("target_risk_allocation_mismatch")
    except (ValueError, TypeError, KeyError):
        reasons.append("target_risk_allocation_mismatch")
    assumptions = dict(outcome.get("backtest_assumptions") or metrics.get("backtest_assumptions") or {})
    actual_execution = dict(binding.get("execution_kwargs") or {})
    execution_keys = (
        "initial_capital",
        "commission_rate",
        "slippage_bps",
        "execution_price_policy",
        "market_ruleset",
        "sell_tax_rate",
        "min_trade_lot",
        "t_plus_one",
    )
    if any(assumptions.get(key) is None for key in execution_keys) or any(
        key not in actual_execution or actual_execution[key] != value for key, value in assumptions.items()
    ):
        reasons.append("target_risk_execution_assumptions_mismatch")
    try:
        if (
            float(actual_execution.get("commission")) != float(assumptions["commission_rate"])
            or float(actual_execution.get("slippage")) != float(assumptions["slippage_bps"]) / 10000.0
        ):
            reasons.append("target_risk_execution_assumptions_mismatch")
    except (ValueError, TypeError, KeyError):
        reasons.append("target_risk_execution_assumptions_mismatch")
    stress = _optional_metric_value(risk, "stress_loss_percent")
    if stress is None or not risk.get("stress_measurable"):
        reasons.append("missing_stress_loss_percent")
    elif stress <= -25.0:
        reasons.append(f"stress_loss_percent {stress:.2f} <= -25.00")
    if _optional_metric_value(risk, "var_percent") is None or not risk.get("var_measurable"):
        reasons.append("missing_var_percent")
    return list(dict.fromkeys(reasons))
