"""Bind the execution, costs and holdout measurements into the screening record."""

from __future__ import annotations

import time

from .execution import CodeRuns
from .layers import LayerEvidence
from .plan import ScreeningPlan


def build_base_result(
    plan: ScreeningPlan,
    runs: CodeRuns,
    evidence: LayerEvidence,
    oos_validation: dict,
    candidate_started_at: float,
) -> dict:
    candidate = plan.candidate
    assumptions = plan.assumptions
    sample_audit = evidence.primary.sample_audit
    target_metrics = evidence.layers["target"]["metrics"]
    combined_metrics = evidence.layers["combined"]["metrics"]
    primary_metrics_payload = evidence.primary.metrics
    primary_layer = evidence.primary.name
    target_codes = plan.target_codes
    evaluated_codes = plan.evaluated_codes
    successful_codes = runs.successful_codes
    return {
        "oos_validation": oos_validation,
        "passed": False,
        "reason_code": "unknown",
        "reason": "初筛回测未完成",
        "strategy_type": plan.strategy_type,
        "sample_count": len(evidence.primary.results),
        "required_sample_count": plan.required_sample_count,
        "evaluated_code_count": len(evaluated_codes),
        "successful_code_count": len(successful_codes),
        "evaluated_codes": evaluated_codes,
        "successful_codes": successful_codes,
        "target_codes": target_codes,
        "representative_codes": plan.representative_codes,
        "code_source": plan.code_source,
        "primary_layer": primary_layer,
        "primary_validation_layer": primary_layer,
        "validation_focus": plan.validation_focus,
        **plan.identity,
        "logic_signature": str(candidate.get("logic_signature") or "").strip() or None,
        "dsl_signature": str(candidate.get("dsl_signature") or "").strip() or None,
        "factor_signature": str(candidate.get("factor_signature") or "").strip() or None,
        "entry_exit_signature": str(candidate.get("entry_exit_signature") or "").strip() or None,
        "queue_wait_ms": 0.0,
        "backtest_run_ms": round((time.perf_counter() - candidate_started_at) * 1000, 2),
        "code_run_ms_total": round(runs.code_run_ms_total, 2),
        "code_run_count": runs.code_run_count,
        "avg_code_ms": round(runs.code_run_ms_total / runs.code_run_count, 2) if runs.code_run_count else 0.0,
        "kline_cache_hit_count": runs.kline_cache_hit_count,
        "skipped_codes": runs.skipped_codes,
        "failed_codes": runs.failed_codes,
        "thresholds": plan.thresholds,
        "constraint_check": dict(candidate.get("constraint_check") or {}),
        "event_window_config": evidence.event_window_config,
        "contamination_summary": evidence.contamination_summary,
        "cost_assumptions": dict(sample_audit.get("cost_assumptions") or {}),
        "explicit_cost_breakdown": dict(sample_audit.get("explicit_cost_breakdown") or {}),
        "implicit_cost_breakdown": dict(sample_audit.get("implicit_cost_breakdown") or {}),
        "tradability_summary": dict(sample_audit.get("tradability_summary") or {}),
        "capacity_summary": dict(sample_audit.get("capacity_summary") or {}),
        "economic_semantics": {
            "holding_rationale": candidate.get("holding_rationale"),
            "alpha_half_life": candidate.get("alpha_half_life"),
            "market_regime_assumption": candidate.get("market_regime_assumption"),
            "position_sizing_rationale": candidate.get("position_sizing_rationale"),
            "capacity_bucket": candidate.get("capacity_bucket")
            or dict(candidate.get("execution_assumptions") or {}).get("capacity_bucket"),
            "turnover_cost_class": candidate.get("turnover_cost_class")
            or dict(candidate.get("execution_assumptions") or {}).get("turnover_cost_class"),
            "expected_turnover_band": candidate.get("expected_turnover_band")
            or dict(candidate.get("holding_horizon") or {}).get("expected_turnover_band"),
            "economic_semantics_score": candidate.get("economic_semantics_score"),
            "economic_semantics_missing_fields": list(
                candidate.get("economic_semantics_missing_fields") or []
            ),
        },
        "implementation_shortfall_model_source": sample_audit.get("implementation_shortfall_model_source"),
        "implementation_shortfall_components": dict(sample_audit.get("implementation_shortfall_components") or {}),
        "position_assumption": sample_audit.get("position_assumption"),
        "backtest_assumptions": assumptions.to_audit_dict(),
        "portfolio_backtest_mode": (
            "portfolio_engine_shared_cash"
            if bool((primary_metrics_payload or {}).get("portfolio_engine_used"))
            else (
                "weighted_multi_name"
                if assumptions.target_weight_scheme != "single_name" and len(target_codes) > 1
                else "single_name"
            )
        ),
        "portfolio_backtest_coverage": (
            1.0
            if bool((primary_metrics_payload or {}).get("portfolio_engine_used"))
            else (
                1.0
                if assumptions.target_weight_scheme != "single_name" and len(target_codes) > 1 and bool(target_metrics)
                else 0.0
            )
        ),
        "layers": evidence.layers,
        "event_window_metrics": dict(evidence.event_window_metrics or target_metrics or combined_metrics),
        "metrics": {},
        "failed_metric": None,
    }
