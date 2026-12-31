"""Explicit experiment built from a mined score, separate from its cross-sectional evidence."""
from __future__ import annotations

from datetime import date
import math

from .factor_evidence import STRICT_FACTOR_THRESHOLDS, check_factor_evidence_identity
from .factor_expression import compile_factor_expression

STRATEGY = "mined_factor_timing"
VERSION = "mined_factor_timing.v1"
SCOPE = "single_symbol_timing_research"
MAX_VALIDATION_AGE_DAYS = 2


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("factor_missing_or_invalid_measurement")
    return value


def _require_measured(summary, execution, params):
    metrics = summary["metrics"]
    evidence = summary["evidence_summary"]
    rating = summary["rating"]
    governance = rating["governance"]
    outputs = summary["persisted_outputs"]
    if (summary.get("quality_status") != "promoted" or summary.get("promotion_block_reasons")
            or rating.get("grade") not in {"A", "B"} or governance.get("admission_blocked") is not False
            or governance.get("quality_profile", "strict") != "strict"
            or governance.get("required_audits_complete") is not True or governance.get("admission_block_reasons")
            or outputs.get("errors") or outputs.get("enabled") is not True
            or (summary.get("qc_shelf_decision") or {}).get("decision") in {"reject", "quarantine", "retire"}):
        raise ValueError("factor_validation_blocked")
    for name in ("lookahead_audit", "multiple_testing"):
        audit = summary[name]
        if audit.get("available") is not True or audit.get("risk_level") not in {"low", "medium"}:
            raise ValueError(f"factor_{name}_not_eligible")

    sign = _number(execution["direction"])
    if sign not in (-1, 1) or sign != evidence.get("factor_direction"):
        raise ValueError("factor_direction_mismatch")
    for value in (execution["admission_ic"], params["factor_pool_current_ic"], metrics["rank_ic_mean"]):
        if _number(value) * sign <= 0:
            raise ValueError("factor_direction_flip")
    if (round(metrics["rank_ic_mean"], 6) != evidence["rank_ic_mean"]
            or round(_number(metrics["rank_ic_ir"]) * sign, 6) != evidence["rank_ic_ir"]
            or metrics["sample_dates"] != evidence["sample_dates"]):
        raise ValueError("factor_evidence_measurement_mismatch")

    minimum = STRICT_FACTOR_THRESHOLDS
    hit_ratio = _number(metrics["positive_ratio" if sign > 0 else "negative_ratio"])
    if (not minimum["min_positive_ratio"] <= hit_ratio <= 1
            or round(hit_ratio, 6) != evidence["positive_ratio"]
            or _number(evidence["sample_dates"]) < minimum["min_sample_dates"]
            or _number(evidence["avg_cross_section_n"]) < minimum["min_avg_cross_section_n"]
            or _number(evidence["ic_history_rows"]) < minimum["min_ic_history_rows"]
            or max(_number(outputs.get(key, 0)) for key in ("ic_history_rows", "ic_history_rows_total")) < minimum["min_ic_history_rows"]
            or abs(metrics["rank_ic_mean"]) < minimum["min_abs_rank_ic_mean"]
            or evidence["rank_ic_ir"] < minimum["min_rank_ic_ir"]):
        raise ValueError("factor_strict_evidence_insufficient")


def _compile_execution(params):
    execution = params["factor_execution"]
    if execution.get("status") == "unavailable":
        raise ValueError(execution.get("reason") or "factor_execution_unavailable")
    if (execution["version"] != VERSION or execution["scope"] != SCOPE or execution["status"] != "research_only"
            or execution["factor_id"] != params["factor_pool_factor_id"] or not execution["factor_id"]
            or not execution["mining_run_id"] or params.get("dsl")
            or params.get("research_only") is not True or params.get("diagnostic_only") is not True):
        raise ValueError("factor_execution_contract_invalid")
    as_of = date.fromisoformat(execution["as_of"])
    measured = date.fromisoformat(execution["last_evaluated_at"][:10])
    if not 0 <= (as_of - measured).days <= MAX_VALIDATION_AGE_DAYS:
        raise ValueError("factor_validation_stale")
    compiled = compile_factor_expression({"expression_dsl": params["factor_dsl"], "inputs": execution["inputs"]})
    if not compiled["valid"] or not compiled["referenced_fields"]:
        raise ValueError("factor_expression_unsupported")
    summary = params["factor_pool_validation_summary"]
    verified = check_factor_evidence_identity(summary["persisted_outputs"], lambda: compiled)
    if verified["status"] != "bound":
        raise ValueError(verified["reason"])
    horizon = execution["horizon_days"]
    if (verified["factor_key"] != execution["factor_key"] or type(horizon) is not int
            or horizon != int(verified["period"]) or params.get("lookback") != horizon):
        raise ValueError("factor_evidence_period_or_key_mismatch")
    _require_measured(summary, execution, params)
    return compiled


def compile_timing_experiment(params):
    """Recheck the original formula and gate at execution, including on a frozen replay."""
    try:
        return _compile_execution(params)
    except (SyntaxError, ValueError, AttributeError, KeyError, TypeError, OverflowError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("factor_"):
            raise
        raise ValueError("factor_execution_contract_invalid") from exc


def bind_timing_experiment(factor, params, as_of):
    """Only new factory candidates opt in. Legacy stored strategies retain their runtime."""
    trace = factor.get("generation_trace")
    period = str(factor.get("evidence_period") or "")
    execution = {
        "status": "research_only", "version": VERSION, "scope": SCOPE,
        "factor_key": factor.get("factor_key"), "factor_id": factor.get("factor_id"),
        "direction": factor.get("factor_direction"), "inputs": factor.get("inputs"),
        "admission_ic": factor.get("admission_ic"), "as_of": str(as_of or "")[:10],
        "last_evaluated_at": str(factor.get("last_evaluated_at") or ""),
        "mining_run_id": trace.get("mining_run_id") if isinstance(trace, dict) else None,
        "horizon_days": int(period) if period.isdigit() and len(period) < 6 else None,
    }
    params.update(factor_execution=execution, diagnostic_only=True, research_only=True,
                  execution_readiness_tier="observe_diagnostic_only")
    try:
        if factor.get("status") != "active" or not execution["factor_key"]:
            raise ValueError("factor_evidence_identity_missing")
        params["lookback"] = execution["horizon_days"]
        compile_timing_experiment(params)
    except ValueError as exc:
        execution.update(status="unavailable", reason=str(exc))
    return execution
