"""Measurements for screening and submission, preserving missing observations."""

from __future__ import annotations

import math
from typing import Any

from ...domain.targets import _extract_target_codes_from_payload, _normalize_research_task_contract
from ..backtest_targets import _safe_float
from ..backtest_trades import TradeProfileMetrics


def _optional_finite_float(value: Any) -> float | None:
    """Keep unavailable ratios missing instead of manufacturing measured zero."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _perturbation_metrics(metrics: dict) -> dict:
    # Parameter stability is only real when the upstream perturbation
    # study supplied it. Do NOT invent it from cross-layer Sharpe
    # dispersion — that is a different signal and was previously
    # mislabeled into hard admission gates.
    if metrics.get("parameter_perturbation_trade_stability") is not None:
        parameter_stability = round(
            float(metrics.get("parameter_perturbation_trade_stability")), 4
        )
    else:
        parameter_stability = None
    # 扰动研究的另外两个统计量（提交侧真实证据）：
    # 交易数对扰动幅度的 Pearson 相关；扰动前后方向一致率。
    # 只在研究真实产出时透传，缺失保持 None，不用 0 补位。
    parameter_trade_count_correlation = (
        round(float(metrics.get("parameter_perturbation_trade_count_correlation")), 4)
        if metrics.get("parameter_perturbation_trade_count_correlation") is not None
        else None
    )
    parameter_direction_agreement = (
        round(float(metrics.get("parameter_perturbation_direction_agreement")), 4)
        if metrics.get("parameter_perturbation_direction_agreement") is not None
        else None
    )
    return {
        "parameter_perturbation_trade_stability": (
            None if parameter_stability is None else round(parameter_stability, 4)
        ),
        "parameter_perturbation_trade_count_correlation": parameter_trade_count_correlation,
        "parameter_perturbation_direction_agreement": parameter_direction_agreement,
    }


def _execution_details(candidate: dict, holding_horizon: dict, execution_assumptions: dict, portfolio_spec: dict) -> dict:
    expected_turnover_band = str(
        candidate.get("expected_turnover_band")
        or holding_horizon.get("expected_turnover_band")
        or dict(candidate.get("rebalance_rule") or {}).get("expected_turnover_band")
        or execution_assumptions.get("expected_turnover_band")
        or ""
    ).strip().lower() or None
    capacity_bucket = str(
        candidate.get("capacity_bucket")
        or execution_assumptions.get("capacity_bucket")
        or portfolio_spec.get("capacity_bucket")
        or ""
    ).strip().lower() or None
    turnover_cost_class = str(
        candidate.get("turnover_cost_class")
        or execution_assumptions.get("turnover_cost_class")
        or ""
    ).strip().lower() or None
    position_sizing_rationale = str(
        candidate.get("position_sizing_rationale")
        or dict(candidate.get("position_sizing") or {}).get("position_sizing_rationale")
        or portfolio_spec.get("position_sizing_rationale")
        or ""
    ).strip() or None
    return {
        "expected_turnover_band": expected_turnover_band,
        "capacity_bucket": capacity_bucket,
        "turnover_cost_class": turnover_cost_class,
        "position_sizing_rationale": position_sizing_rationale,
    }


class ValidationMetrics(TradeProfileMetrics):
    @classmethod
    def _derive_trade_validation_metrics(cls, candidate: dict, result: dict) -> dict[str, Any]:
        metrics = dict(result.get("metrics") or {})
        layers = dict(result.get("layers") or {})
        target_metrics = dict((layers.get("target") or {}).get("metrics") or {})
        representative_metrics = dict((layers.get("representative") or {}).get("metrics") or {})
        combined_metrics = dict((layers.get("combined") or {}).get("metrics") or {})
        event_window_metrics = dict(result.get("event_window_metrics") or {})
        research_task = _normalize_research_task_contract(candidate.get("research_task") or {})
        event_window = dict(research_task.get("event_window") or {})
        holding_window = dict(research_task.get("holding_window") or {})
        holding_horizon = dict(candidate.get("holding_horizon") or {})
        risk_rules = dict(candidate.get("risk_rules") or {})
        execution_assumptions = dict(candidate.get("execution_assumptions") or {})
        portfolio_spec = dict(candidate.get("portfolio_spec") or {})

        trade_count = float(metrics.get("trades_count") or metrics.get("trade_count") or 0.0)
        avg_holding_days = float(
            metrics.get("avg_holding_days")
            or holding_window.get("max_days")
            or holding_horizon.get("max_days")
            or risk_rules.get("max_holding_days")
            or 0.0
        )
        turnover_proxy = float(metrics.get("turnover_proxy") or 0.0)
        if turnover_proxy <= 0 and trade_count > 0:
            turnover_proxy = round(trade_count / max(avg_holding_days, 5.0), 4) if avg_holding_days > 0 else float(trade_count)

        holdout = dict(result.get("oos_validation") or {})
        target_layer_oos_return = (
            float(holdout["total_return"])
            if holdout.get("status") == "measured" and holdout.get("total_return") is not None
            else None
        )
        target_backtest_return = float(target_metrics.get("total_return") or metrics.get("total_return") or 0.0)
        representative_return = float(representative_metrics.get("total_return") or 0.0)
        combined_return = float(combined_metrics.get("total_return") or metrics.get("total_return") or 0.0)
        # Preserve numeric validation of the event return even when the audit
        # reports the abnormal return separately.
        float(
            event_window_metrics.get("bhar")
            or event_window_metrics.get("abnormal_return")
            or event_window_metrics.get("total_return")
            or target_layer_oos_return
            or combined_return
            or 0.0
        )
        target_layer_abnormal_return = round(
            float(event_window_metrics.get("abnormal_return"))
            if event_window_metrics.get("abnormal_return") is not None
            else target_backtest_return - representative_return,
            4,
        )

        post_event_decay = (
            round(float(event_window_metrics.get("post_event_decay")), 4)
            if event_window_metrics.get("post_event_decay") is not None
            else None
        )

        event_window_hit_ratio = (
            round(float(event_window_metrics.get("hit_ratio")), 4)
            if event_window_metrics.get("hit_ratio") is not None
            else None
        )

        lookback_days = float((research_task.get("estimation_window") or {}).get("lookback_days") or 60.0)
        post_days = float(event_window.get("post_days") or holding_window.get("max_days") or avg_holding_days or 20.0)
        observation_days = cls._trade_density_observation_days(
            metrics=metrics,
            target_metrics=target_metrics,
            combined_metrics=combined_metrics,
            event_window_metrics=event_window_metrics,
            lookback_days=lookback_days,
            post_days=post_days,
            trade_count=trade_count,
            avg_holding_days=avg_holding_days,
        )
        trade_density = round(trade_count / observation_days * 20.0, 4)

        perturbation = _perturbation_metrics(metrics)
        execution_details = _execution_details(candidate, holding_horizon, execution_assumptions, portfolio_spec)

        trade_profile_metrics = cls._trade_profile_from_metric(metrics)
        if not trade_profile_metrics.get("trade_profile_available"):
            primary_layer = str(result.get("primary_validation_layer") or result.get("primary_layer") or "").strip().lower()
            layer_profile = (
                dict((layers.get("target") or {}).get("trade_profile") or {})
                if primary_layer == "target"
                else dict((layers.get("combined") or {}).get("trade_profile") or {})
            )
            if layer_profile.get("trade_profile_available"):
                trade_profile_metrics = layer_profile

        return {
            "avg_holding_days": round(avg_holding_days, 4),
            "turnover_proxy": round(turnover_proxy, 4),
            "target_layer_oos_return": round(target_layer_oos_return, 4) if target_layer_oos_return is not None else None,
            "target_backtest_return": round(target_backtest_return, 4),
            "oos_validation": holdout or {"status": "unavailable", "reason": "missing_oos_validation_contract"},
            "target_layer_abnormal_return": round(target_layer_abnormal_return, 4),
            "event_window_hit_ratio": (
                None if event_window_hit_ratio is None else round(event_window_hit_ratio, 4)
            ),
            "post_event_decay": None if post_event_decay is None else round(post_event_decay, 4),
            "trade_density": round(trade_density, 4),
            **perturbation,
            "event_metrics_fabricated": False,
            "event_study_mode": str(event_window_metrics.get("event_study_mode") or "").strip().lower() or None,
            "event_sample_count": int(event_window_metrics.get("event_sample_count") or 0),
            "event_anchor_count": int(event_window_metrics.get("event_anchor_count") or 0),
            "control_group_count": int(event_window_metrics.get("control_group_count") or 0),
            "event_sample_source": event_window_metrics.get("event_sample_source"),
            "event_time_anchors": list(event_window_metrics.get("event_time_anchors") or [])[:8],
            "traceable_to_event_samples": bool(event_window_metrics.get("traceable_to_event_samples")),
            "event_audit_incomplete": bool(event_window_metrics.get("event_audit_incomplete")),
            **execution_details,
            "market_regime_assumption": candidate.get("market_regime_assumption"),
            **trade_profile_metrics,
        }

    @staticmethod
    def _build_backtest_metrics_contract(candidate: dict, result: dict) -> dict[str, Any]:
        payload = dict(result or {})
        metrics = dict(payload.get("metrics") or {})
        layers = dict(payload.get("layers") or {})
        primary_layer = str(
            payload.get("primary_validation_layer")
            or payload.get("primary_layer")
            or "combined"
        ).strip().lower() or "combined"
        target_metrics = dict((layers.get("target") or {}).get("metrics") or {})
        combined_metrics = dict((layers.get("combined") or {}).get("metrics") or metrics)
        primary_metrics = (
            target_metrics
            if primary_layer == "target" and target_metrics
            else combined_metrics
        )
        sharpe_ratio = _safe_float(primary_metrics.get("sharpe_ratio"), _safe_float(metrics.get("sharpe_ratio")))
        post_cost_sharpe = _safe_float(
            primary_metrics.get("post_cost_sharpe"),
            _safe_float(metrics.get("post_cost_sharpe"), sharpe_ratio),
        )
        trades_count = int(
            primary_metrics.get("trades_count")
            or primary_metrics.get("trade_count")
            or metrics.get("trades_count")
            or metrics.get("trade_count")
            or 0
        )
        max_drawdown = _safe_float(primary_metrics.get("max_drawdown"), _safe_float(metrics.get("max_drawdown")))
        win_rate = _safe_float(primary_metrics.get("win_rate"), _safe_float(metrics.get("win_rate")))
        target_codes = list(payload.get("target_codes") or _extract_target_codes_from_payload(candidate))
        required_fields = {
            "sharpe_ratio": sharpe_ratio,
            "post_cost_sharpe": post_cost_sharpe,
            "trades_count": trades_count,
            "max_drawdown": max_drawdown,
            "validation_focus": payload.get("validation_focus"),
            "code_source": payload.get("code_source"),
        }
        missing_fields = [key for key, value in required_fields.items() if value in (None, "", [])]
        status = "present" if not missing_fields else ("partial" if len(missing_fields) < len(required_fields) else "missing")
        return {
            "contract_version": "strategy_factory.backtest_metrics_contract.v1",
            "status": status,
            "available": status != "missing",
            "missing_fields": missing_fields,
            "sharpe_ratio": round(sharpe_ratio, 6),
            "post_cost_sharpe": round(post_cost_sharpe, 6),
            "trade_count": trades_count,
            "trades_count": trades_count,
            "max_drawdown": round(max_drawdown, 6),
            "win_rate": round(win_rate, 6),
            # An explicit None means the primary sample has no estimable loss
            # denominator. It must reach admission as missing_profit_factor.
            "profit_factor": _optional_finite_float(
                primary_metrics["profit_factor"]
                if "profit_factor" in primary_metrics
                else metrics.get("profit_factor")
            ),
            "expectancy": _safe_float(primary_metrics.get("expectancy"), _safe_float(metrics.get("expectancy"))),
            "expectancy_return": _safe_float(primary_metrics.get("expectancy_return"), _safe_float(metrics.get("expectancy_return"))),
            "payoff_ratio": _safe_float(primary_metrics.get("payoff_ratio"), _safe_float(metrics.get("payoff_ratio"))),
            "breakeven_win_rate": _safe_float(
                primary_metrics.get("breakeven_win_rate"),
                _safe_float(metrics.get("breakeven_win_rate")),
            ),
            "trade_distribution": dict(primary_metrics.get("trade_distribution") or metrics.get("trade_distribution") or {}),
            "validation_focus": payload.get("validation_focus"),
            "primary_validation_layer": primary_layer,
            "code_source": payload.get("code_source"),
            "target_codes": list(target_codes),
        }
