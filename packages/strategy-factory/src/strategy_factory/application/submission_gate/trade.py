"""Evaluate trading metrics under one profile and admission level."""

from __future__ import annotations

from typing import Any, Optional

from ...domain.constants import TRADE_GATE_PROFILE_THRESHOLDS
from ..quality_reporting import normalize_quality_gate_result, safe_metric_value
from .adjustment import resolve_attempt_adjustment
from .normalize import _materialize_backtest_metrics_contract
from .policy import (
    _INCUBATION_OBSERVE_MDD_SOFT_BAND,
    _INCUBATION_OBSERVE_POST_COST_SHARPE_FLOOR,
    _INCUBATION_OBSERVE_TARGET_LAYER_OOS_SOFT_BAND,
    _INCUBATION_OBSERVE_TRADE_COUNT_FLOOR,
)
from .statistical import _optional_metric_value
from .thresholds import (
    _admission_threshold_bundle,
    _effective_live_multiple_testing_thresholds,
    _live_multiple_testing_reasons,
    _target_only_live_trade_family,
)


def _trade_gate_thresholds(
    strategy: dict,
    profile: dict[str, Any],
    attempt_adjustment: dict[str, Any],
    *,
    admission_level: str = "incubation",
) -> dict[str, float]:
    penalty = float(attempt_adjustment.get("penalty") or 0.0)
    validation_focus = str(profile.get("validation_focus") or "target_plus_representative")
    is_event = (
        str(profile.get("profile") or "") == "event_trade_validation" or validation_focus == "event_target_only"
    )
    trade_profiles = dict(
        _admission_threshold_bundle(admission_level).get("trade_profiles") or TRADE_GATE_PROFILE_THRESHOLDS
    )
    base = dict(
        trade_profiles.get("event_trade_validation" if is_event else "default")
        or TRADE_GATE_PROFILE_THRESHOLDS["default"]
    )
    if admission_level == "live":
        family = _target_only_live_trade_family(strategy, profile)
        if family == "quality_factor":
            base["trade_count_min"] = min(float(base.get("trade_count_min", 8.0)), 4.0)
        elif family in {"ma_cross", "momentum"}:
            base["trade_count_min"] = min(float(base.get("trade_count_min", 8.0)), 6.0)
    return {
        "post_cost_sharpe_min": float(base.get("post_cost_sharpe_min", 0.10)) + penalty,
        "trade_count_min": float(base.get("trade_count_min", 4.0)),
        "total_return_min": float(base.get("total_return_min", -0.02)),
        "target_layer_oos_return_min": float(base.get("target_layer_oos_return_min", -0.01)),
        "max_drawdown_max": float(base.get("max_drawdown_max", 0.45)),
        "event_window_hit_ratio_min": float(base.get("event_window_hit_ratio_min", 0.0)),
        "post_event_decay_min": float(base.get("post_event_decay_min", -1.0)),
        "trade_density_max": float(base.get("trade_density_max", 1.2)),
        "parameter_perturbation_trade_stability_min": float(
            base.get("parameter_perturbation_trade_stability_min", 0.25)
        ),
        # PR-S14: 命中率 / 盈亏比 / profit_factor / expectancy 门禁
        "profit_factor_min": float(base.get("profit_factor_min", 1.2)),
        "payoff_ratio_min": float(base.get("payoff_ratio_min", 0.8)),
        "win_rate_min": float(base.get("win_rate_min", 0.30)),
        "expectancy_min": float(base.get("expectancy_min", 0.0)),
    }


def _has_trade_validation_audit(backtest_metrics: Optional[dict]) -> bool:
    metrics = _materialize_backtest_metrics_contract(backtest_metrics)
    required_markers = {
        "post_cost_sharpe",
        "target_layer_oos_return",
        "target_layer_abnormal_return",
        "event_window_hit_ratio",
        "post_event_decay",
        "trade_density",
        "parameter_perturbation_trade_stability",
        "primary_validation_layer",
    }
    return any(key in metrics and metrics.get(key) is not None for key in required_markers)


def _trade_validation_audit_mode(
    *,
    incubation_budget_track: Optional[str] = None,
    submission_lane: Optional[str] = None,
) -> str:
    track = str(incubation_budget_track or "").strip().lower()
    lane = str(submission_lane or "").strip().lower()
    if lane == "live_ready_review" or track in {"formal_incubation", "live_ready_review"}:
        return "hard_fail"
    return "research_only_fallback"


def _can_soften_incubation_trade_metric(
    *,
    admission_level: str,
    post_cost_sharpe: float,
    trade_count: float,
    target_layer_abnormal_return: float,
    primary_validation_layer: str,
    is_event: bool,
) -> bool:
    if admission_level != "incubation":
        return False
    if trade_count < _INCUBATION_OBSERVE_TRADE_COUNT_FLOOR:
        return False
    if post_cost_sharpe < _INCUBATION_OBSERVE_POST_COST_SHARPE_FLOOR:
        return False
    if target_layer_abnormal_return > 0.0:
        return True
    if is_event:
        return False
    return primary_validation_layer in {"target", "combined"}


def _evaluate_trade_profile(
    strategy: dict,
    profile: dict[str, Any],
    backtest_metrics: Optional[dict],
    risk_report: Optional[dict],
    *,
    admission_level: str = "incubation",
    attempt_adjustment: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    metrics = dict(backtest_metrics or {})
    metric_source_audit = dict(metrics.get("metric_source_audit") or {})
    attempt_adjustment = resolve_attempt_adjustment(strategy, attempt_adjustment=attempt_adjustment)
    thresholds = _trade_gate_thresholds(
        strategy,
        profile,
        attempt_adjustment,
        admission_level=admission_level,
    )
    validation_focus = str(profile.get("validation_focus") or "target_plus_representative")
    is_event = (
        str(profile.get("profile") or "") == "event_trade_validation" or validation_focus == "event_target_only"
    )
    reasons: list[str] = []
    warnings: list[str] = []

    post_cost_sharpe = _optional_metric_value(metrics, "post_cost_sharpe", "sharpe_ratio")
    total_return = safe_metric_value(metrics, "total_return", "target_layer_oos_return")
    target_layer_oos_return = _optional_metric_value(metrics, "target_layer_oos_return")
    holdout = dict(metrics.get("oos_validation") or {})
    if target_layer_oos_return is not None and not (
        holdout.get("status") == "measured"
        and holdout.get("source") == "frozen_candidate_holdout_replay"
        and holdout.get("sealed") is True
        and holdout.get("excluded_from_selection") is True
    ):
        target_layer_oos_return = None
        reasons.append("unverified_target_layer_oos_return")
    target_layer_abnormal_return = safe_metric_value(
        metrics, "target_layer_abnormal_return", "target_layer_oos_return", "total_return"
    )
    trade_count = _optional_metric_value(metrics, "trade_count", "trades_count")
    max_drawdown_raw = _optional_metric_value(metrics, "max_drawdown")
    max_drawdown = abs(max_drawdown_raw) if max_drawdown_raw is not None else None
    avg_holding_days = safe_metric_value(metrics, "avg_holding_days")
    turnover_proxy = safe_metric_value(metrics, "turnover_proxy")
    if turnover_proxy <= 0 and (trade_count or 0) > 0:
        turnover_proxy = (
            round(trade_count / max(avg_holding_days, 5.0), 4) if avg_holding_days > 0 else float(trade_count)
        )
    event_window_hit_ratio = _optional_metric_value(metrics, "event_window_hit_ratio")
    post_event_decay = _optional_metric_value(metrics, "post_event_decay")
    trade_density = safe_metric_value(metrics, "trade_density")
    parameter_stability = _optional_metric_value(metrics, "parameter_perturbation_trade_stability")
    primary_validation_layer = str(metrics.get("primary_validation_layer") or "").strip().lower()
    event_study_mode = str(metrics.get("event_study_mode") or "").strip().lower()
    event_sample_count = int(safe_metric_value(metrics, "event_sample_count"))
    event_anchor_count = int(safe_metric_value(metrics, "event_anchor_count"))
    control_group_count = int(safe_metric_value(metrics, "control_group_count"))
    event_sample_source = metrics.get("event_sample_source")
    event_time_anchors = list(metrics.get("event_time_anchors") or [])
    traceable_to_event_samples = bool(metrics.get("traceable_to_event_samples"))
    event_audit_incomplete = bool(metrics.get("event_audit_incomplete"))
    observe_softening_allowed = _can_soften_incubation_trade_metric(
        admission_level=admission_level,
        post_cost_sharpe=post_cost_sharpe if post_cost_sharpe is not None else 0.0,
        trade_count=trade_count if trade_count is not None else 0.0,
        target_layer_abnormal_return=target_layer_abnormal_return,
        primary_validation_layer=primary_validation_layer,
        is_event=is_event,
    )

    if post_cost_sharpe is None:
        reasons.append("missing_post_cost_sharpe")
    elif post_cost_sharpe < thresholds["post_cost_sharpe_min"]:
        reasons.append(f"post_cost_sharpe {post_cost_sharpe:.3f} < {thresholds['post_cost_sharpe_min']:.3f}")
    if trade_count is None:
        reasons.append("missing_trade_count")
    elif trade_count < thresholds["trade_count_min"]:
        reasons.append(f"trade_count {trade_count:.0f} < {thresholds['trade_count_min']:.0f}")
    if total_return < thresholds["total_return_min"]:
        warnings.append(f"total_return {total_return:.3f} < {thresholds['total_return_min']:.3f}")
    if target_layer_oos_return is None:
        reasons.append("missing_target_layer_oos_return")
    elif target_layer_oos_return < thresholds["target_layer_oos_return_min"]:
        target_layer_reason = f"target_layer_oos_return {target_layer_oos_return:.3f} < {thresholds['target_layer_oos_return_min']:.3f}"
        target_layer_shortfall = thresholds["target_layer_oos_return_min"] - target_layer_oos_return
        if observe_softening_allowed and target_layer_shortfall <= _INCUBATION_OBSERVE_TARGET_LAYER_OOS_SOFT_BAND:
            warnings.append(f"{target_layer_reason} [observe_band]")
        else:
            reasons.append(target_layer_reason)
    if max_drawdown is None:
        reasons.append("missing_max_drawdown")
    elif max_drawdown > thresholds["max_drawdown_max"]:
        drawdown_reason = f"max_drawdown {max_drawdown:.3f} > {thresholds['max_drawdown_max']:.3f}"
        drawdown_excess = max_drawdown - thresholds["max_drawdown_max"]
        if observe_softening_allowed and drawdown_excess <= _INCUBATION_OBSERVE_MDD_SOFT_BAND:
            warnings.append(f"{drawdown_reason} [observe_band]")
        else:
            reasons.append(drawdown_reason)
    if thresholds["event_window_hit_ratio_min"] > 0:
        if event_window_hit_ratio is None:
            if admission_level in {"incubation", "live"}:
                reasons.append("missing_event_window_hit_ratio")
            else:
                warnings.append("event_window_hit_ratio_missing")
        elif event_window_hit_ratio < thresholds["event_window_hit_ratio_min"]:
            reasons.append(
                f"event_window_hit_ratio {event_window_hit_ratio:.3f} < {thresholds['event_window_hit_ratio_min']:.3f}"
            )
    if post_event_decay is None:
        warnings.append("missing_post_event_decay")
    elif post_event_decay < thresholds["post_event_decay_min"]:
        warnings.append(f"post_event_decay {post_event_decay:.3f} < {thresholds['post_event_decay_min']:.3f}")
    if trade_density > thresholds["trade_density_max"]:
        density_reason = f"trade_density {trade_density:.3f} > {thresholds['trade_density_max']:.3f}"
        if admission_level in {"incubation", "live"}:
            reasons.append(density_reason)
        else:
            warnings.append(density_reason)
    if parameter_stability is None:
        if admission_level in {"incubation", "live"}:
            reasons.append("missing_parameter_perturbation_trade_stability")
        else:
            warnings.append("missing_parameter_perturbation_trade_stability")
    elif parameter_stability < thresholds["parameter_perturbation_trade_stability_min"]:
        stability_reason = (
            "parameter_perturbation_trade_stability "
            f"{parameter_stability:.3f} < {thresholds['parameter_perturbation_trade_stability_min']:.3f}"
        )
        if admission_level in {"incubation", "live"}:
            reasons.append(stability_reason)
        else:
            warnings.append(stability_reason)
    if is_event:
        if event_sample_count <= 0:
            reasons.append("event_sample_count_missing")
        if event_audit_incomplete:
            reasons.append("event_audit_incomplete")
        if event_study_mode and event_study_mode != "sample_driven":
            reasons.append(f"event_study_mode_{event_study_mode}")
        if str(event_sample_source or "").strip().lower() == "auto_context_minimal":
            reasons.append("event_sample_source_auto_context_minimal")
        if event_sample_count > 0 and not traceable_to_event_samples:
            reasons.append("event_sample_traceability_missing")

    risk = dict(risk_report or {})
    stress_loss_percent = _optional_metric_value(risk, "stress_loss_percent")
    # Only require stress when a risk_report object was provided. Callers that
    # omit risk_report entirely keep the historical soft path (warning only).
    if risk_report is None:
        if stress_loss_percent is not None and stress_loss_percent <= -25.0:
            reasons.append(f"stress_loss_percent {stress_loss_percent:.2f} <= -25.00")
    elif stress_loss_percent is None:
        if admission_level in {"incubation", "live"}:
            reasons.append("missing_stress_loss_percent")
        else:
            warnings.append("missing_stress_loss_percent")
    elif stress_loss_percent <= -25.0:
        reasons.append(f"stress_loss_percent {stress_loss_percent:.2f} <= -25.00")

    # PR-S15: Walk-Forward 样本外指标门禁
    # Missing ≠ 0: if the key is present, always compare (including negative OOS).
    # If the key is absent, do not invent a pass.
    walk_forward_efficiency = _optional_metric_value(metrics, "walk_forward_efficiency")
    out_of_sample_sharpe = _optional_metric_value(metrics, "out_of_sample_sharpe")
    out_of_sample_profit_factor = _optional_metric_value(metrics, "out_of_sample_profit_factor")
    _oos_keys_present = any(
        key in metrics
        for key in (
            "walk_forward_efficiency",
            "out_of_sample_sharpe",
            "out_of_sample_profit_factor",
        )
    )
    if _oos_keys_present:
        if walk_forward_efficiency is None:
            reasons.append("missing_walk_forward_efficiency")
        elif walk_forward_efficiency < 0.5:
            reasons.append(f"walk_forward_efficiency {walk_forward_efficiency:.3f} < 0.500 (overfit risk)")
        if out_of_sample_sharpe is None:
            reasons.append("missing_out_of_sample_sharpe")
        elif out_of_sample_sharpe < 0.30:
            reasons.append(f"out_of_sample_sharpe {out_of_sample_sharpe:.3f} < 0.300")
        if out_of_sample_profit_factor is None:
            warnings.append("missing_out_of_sample_profit_factor")
        elif out_of_sample_profit_factor < 1.2:
            warnings.append(f"out_of_sample_profit_factor {out_of_sample_profit_factor:.3f} < 1.200")

    # PR-A3: 命中率 / 利润因子 / 期望值门禁
    # missing → hard fail on incubation/live; explicit 0 participates in compare.
    win_rate = _optional_metric_value(metrics, "win_rate")
    profit_factor = _optional_metric_value(metrics, "profit_factor")
    expectancy = _optional_metric_value(metrics, "expectancy")
    breakeven_wr = _optional_metric_value(metrics, "breakeven_win_rate")
    strategy_type = str(strategy.get("strategy_type") or "").strip().lower()
    if strategy_type in {"momentum", "ma_cross", "volatility_breakout", "breakout"}:
        _min_wr, _min_pf = 0.40, 1.8
    elif strategy_type in {"rsi", "mean_reversion", "mean_reversion_short", "gap_fill"}:
        _min_wr, _min_pf = 0.55, 1.5
    elif strategy_type in {"multi_factor", "value_factor", "quality_factor", "growth_factor"}:
        _min_wr, _min_pf = 0.50, 1.5
    else:
        _min_wr, _min_pf = 0.45, 1.5
    if win_rate is None:
        if admission_level in {"incubation", "live"}:
            reasons.append("missing_win_rate")
        else:
            warnings.append("missing_win_rate")
    elif win_rate < _min_wr:
        reasons.append(f"win_rate {win_rate:.3f} < {_min_wr:.3f}")
    if profit_factor is None:
        if admission_level in {"incubation", "live"}:
            reasons.append("missing_profit_factor")
        else:
            warnings.append("missing_profit_factor")
    elif profit_factor < _min_pf:
        reasons.append(f"profit_factor {profit_factor:.3f} < {_min_pf:.3f}")
    if expectancy is not None and expectancy <= 0 and (trade_count or 0) >= 10:
        reasons.append(f"expectancy {expectancy:.4f} <= 0 (negative expected value)")
    if breakeven_wr is not None and win_rate is not None and (win_rate - breakeven_wr) < 0.05:
        warnings.append(
            f"win_rate_margin_over_breakeven {win_rate - breakeven_wr:.3f} < 0.05 (thin safety margin)"
        )

    if admission_level == "live":
        mt_thresholds = _effective_live_multiple_testing_thresholds(strategy, profile, metrics)
        reasons.extend(_live_multiple_testing_reasons(metrics, mt_thresholds))

    return normalize_quality_gate_result(
        {
            "passed": len(reasons) == 0,
            "passed_strict": len(reasons) == 0,
            "profile": profile.get("profile"),
            "validation_focus": profile.get("validation_focus"),
            "primary_validation_layer": profile.get("primary_validation_layer"),
            "attempt_adjustment": attempt_adjustment,
            "thresholds": thresholds,
            "admission_level": admission_level,
            "reasons": reasons,
            "warnings": warnings,
            "trade_count": None if trade_count is None else round(trade_count, 4),
            "avg_holding_days": round(avg_holding_days, 4),
            "turnover_proxy": round(turnover_proxy, 4),
            "post_cost_sharpe": None if post_cost_sharpe is None else round(post_cost_sharpe, 4),
            "target_layer_oos_return": round(target_layer_oos_return, 4)
            if target_layer_oos_return is not None
            else None,
            "oos_validation": holdout,
            "target_layer_abnormal_return": round(target_layer_abnormal_return, 4),
            "event_window_hit_ratio": None if event_window_hit_ratio is None else round(event_window_hit_ratio, 4),
            "post_event_decay": None if post_event_decay is None else round(post_event_decay, 4),
            "trade_density": round(trade_density, 4),
            "parameter_perturbation_trade_stability": (
                None if parameter_stability is None else round(parameter_stability, 4)
            ),
            "event_study_mode": event_study_mode or None,
            "event_sample_count": int(event_sample_count),
            "event_anchor_count": int(event_anchor_count),
            "control_group_count": int(control_group_count),
            "event_sample_source": event_sample_source,
            "event_time_anchors": event_time_anchors[:8],
            "traceable_to_event_samples": bool(traceable_to_event_samples),
            "event_audit_incomplete": bool(event_audit_incomplete),
            "profit_factor": None if profit_factor is None else round(profit_factor, 4),
            "expectancy": round(expectancy, 4) if expectancy is not None else None,
            "expectancy_return": round(safe_metric_value(metrics, "expectancy_return"), 6),
            "win_rate": None if win_rate is None else round(win_rate, 4),
            "metric_source_audit": metric_source_audit,
            "max_drawdown": None if max_drawdown is None else round(max_drawdown, 4),
        }
    )


def _evaluate_trade_profile_for_admission(
    strategy: dict,
    profile: dict[str, Any],
    gate_payload: Optional[dict],
    risk_report: Optional[dict],
    *,
    admission_level: str,
    attempt_adjustment: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    try:
        return _evaluate_trade_profile(
            strategy,
            profile,
            gate_payload,
            risk_report,
            admission_level=admission_level,
            attempt_adjustment=attempt_adjustment,
        )
    except TypeError as exc:
        message = str(exc)
        if "unexpected keyword argument" not in message:
            raise
        return _evaluate_trade_profile(strategy, profile, gate_payload, risk_report)
