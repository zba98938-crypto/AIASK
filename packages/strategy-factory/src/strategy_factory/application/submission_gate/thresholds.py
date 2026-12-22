"""Look up the existing thresholds by admission level and target focus."""

from __future__ import annotations

import logging
from typing import Any, Optional

from ...domain.constants import INCUBATION_ADMISSION_THRESHOLDS, QUALITY_GATE_THRESHOLDS
from .normalize import _normalize_text, _strategy_payload_value
from .policy import (
    _ADMISSION_THRESHOLD_SETS,
    _TARGET_ONLY_VALIDATION_FOCUSES,
    _TRADE_AWARE_VALIDATION_GRADE_FAMILIES,
)

logger = logging.getLogger(__name__)


def _admission_threshold_bundle(admission_level: str) -> dict[str, Any]:
    normalized = str(admission_level or "incubation").strip().lower()
    return dict(_ADMISSION_THRESHOLD_SETS.get(normalized) or INCUBATION_ADMISSION_THRESHOLDS)


def _multiple_testing_thresholds(admission_level: str) -> dict[str, float]:
    base = dict(_admission_threshold_bundle(admission_level).get("multiple_testing") or {})
    return {
        # DSR is a probability in [0, 1]; -0.10 was a tautological floor.
        "deflated_sharpe_ratio_min": float(base.get("deflated_sharpe_ratio_min", 0.0)),
        "pbo_max": float(base.get("pbo_max", 0.75)),
        "white_reality_check_pvalue_max": float(base.get("white_reality_check_pvalue_max", 0.35)),
        "hansen_spa_pvalue_max": float(base.get("hansen_spa_pvalue_max", 0.35)),
    }


def _review_gate_thresholds(admission_level: str) -> dict[str, float]:
    base = dict(_admission_threshold_bundle(admission_level).get("review") or {})
    return {
        "committee_final_score_min": float(base.get("committee_final_score_min", 0.0)),
        "promotion_review_score_min": float(base.get("promotion_review_score_min", 0.0)),
    }


def _statistical_gate_thresholds(
    attempt_adjustment: dict[str, Any],
    *,
    admission_level: str = "incubation",
) -> dict[str, float]:
    penalty = float(attempt_adjustment.get("penalty") or 0.0)
    base = dict(
        _admission_threshold_bundle(admission_level).get("statistical_validation") or QUALITY_GATE_THRESHOLDS
    )
    return {
        "walk_forward_ic_ir_min": float(base.get("walk_forward_ic_ir_min", 0.30)) + penalty,
        "purged_kfold_ic_min": float(base.get("purged_kfold_ic_min", 0.02)) + penalty / 2.0,
        "bootstrap_ci_lower_min": float(base.get("bootstrap_ci_lower_min", 0.0)) + penalty / 3.0,
        "param_sensitivity_max": float(base.get("param_sensitivity_max", 0.30)),
    }


def _first_float_value(payload: Optional[dict], *keys: str) -> Optional[float]:
    data = dict(payload or {})
    for key in keys:
        if key not in data or data.get(key) is None:
            continue
        try:
            return float(data.get(key) or 0.0)
        except Exception as _swallowed:
            logger.warning("thresholds: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            continue
    return None


def _live_multiple_testing_reasons(payload: Optional[dict], thresholds: dict[str, float]) -> list[str]:
    normalized = dict(payload or {})
    reasons: list[str] = []
    multiple_testing_mode = str(normalized.get("multiple_testing_mode") or "").strip().lower()
    if multiple_testing_mode != "formal_runtime":
        reasons.append("formal_multiple_testing_mode_required_for_live_admission")

    deflated_sharpe = _first_float_value(normalized, "deflated_sharpe_ratio")
    pbo = _first_float_value(normalized, "pbo")
    white_rc = _first_float_value(normalized, "white_reality_check_pvalue")
    spa_pvalue = _first_float_value(normalized, "hansen_spa_pvalue")

    if deflated_sharpe is None:
        reasons.append("deflated_sharpe_missing_for_live_admission")
    elif deflated_sharpe < thresholds["deflated_sharpe_ratio_min"]:
        reasons.append(f"deflated_sharpe {deflated_sharpe:.3f} < {thresholds['deflated_sharpe_ratio_min']:.3f}")
    if pbo is None:
        reasons.append("pbo_missing_for_live_admission")
    elif pbo > thresholds["pbo_max"]:
        reasons.append(f"pbo {pbo:.3f} > {thresholds['pbo_max']:.3f}")
    if white_rc is None:
        reasons.append("white_reality_check_missing_for_live_admission")
    elif white_rc > thresholds["white_reality_check_pvalue_max"]:
        reasons.append(
            f"white_reality_check_pvalue {white_rc:.3f} > {thresholds['white_reality_check_pvalue_max']:.3f}"
        )
    if spa_pvalue is None:
        reasons.append("hansen_spa_missing_for_live_admission")
    elif spa_pvalue > thresholds["hansen_spa_pvalue_max"]:
        reasons.append(f"hansen_spa_pvalue {spa_pvalue:.3f} > {thresholds['hansen_spa_pvalue_max']:.3f}")
    return reasons


def _target_only_live_trade_family(
    strategy: dict,
    profile: dict[str, Any],
    payload: Optional[dict] = None,
) -> str | None:
    profile_name = _normalize_text(profile.get("profile"))
    validation_focus = _normalize_text(
        profile.get("validation_focus") or dict(payload or {}).get("validation_focus")
    )
    multiple_testing_cohort_mode = _normalize_text(dict(payload or {}).get("multiple_testing_cohort_mode"))
    if profile_name != "trade_rule_validation":
        return None
    if validation_focus not in _TARGET_ONLY_VALIDATION_FOCUSES:
        return None
    if multiple_testing_cohort_mode and multiple_testing_cohort_mode != "target_only":
        return None
    family = _normalize_text(
        _strategy_payload_value(strategy, "candidate_family")
        or _strategy_payload_value(strategy, "candidate_family_id")
        or strategy.get("strategy_type")
    )
    if family in _TRADE_AWARE_VALIDATION_GRADE_FAMILIES:
        return family
    return None


def _effective_live_multiple_testing_thresholds(
    strategy: dict,
    profile: dict[str, Any],
    payload: Optional[dict],
) -> dict[str, float]:
    thresholds = dict(_multiple_testing_thresholds("live"))
    family = _target_only_live_trade_family(strategy, profile, payload)
    if not family:
        return thresholds
    thresholds["deflated_sharpe_ratio_min"] = min(
        thresholds["deflated_sharpe_ratio_min"],
        0.0,
    )
    if family == "quality_factor":
        thresholds["pbo_max"] = max(thresholds["pbo_max"], 0.80)
        thresholds["white_reality_check_pvalue_max"] = max(
            thresholds["white_reality_check_pvalue_max"],
            0.20,
        )
        thresholds["hansen_spa_pvalue_max"] = max(
            thresholds["hansen_spa_pvalue_max"],
            0.20,
        )
    elif family == "ma_cross":
        thresholds["pbo_max"] = max(thresholds["pbo_max"], 0.75)
        thresholds["white_reality_check_pvalue_max"] = max(
            thresholds["white_reality_check_pvalue_max"],
            0.30,
        )
        thresholds["hansen_spa_pvalue_max"] = max(
            thresholds["hansen_spa_pvalue_max"],
            0.30,
        )
    elif family == "momentum":
        thresholds["pbo_max"] = max(thresholds["pbo_max"], 0.70)
        thresholds["white_reality_check_pvalue_max"] = max(
            thresholds["white_reality_check_pvalue_max"],
            0.25,
        )
        thresholds["hansen_spa_pvalue_max"] = max(
            thresholds["hansen_spa_pvalue_max"],
            0.25,
        )
    return thresholds
