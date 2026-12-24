"""Build the statistical gate input while preserving missing, derived and measured fields."""

from __future__ import annotations

import logging
from typing import Any, Optional

import numpy as np

from ...domain.strategy_profile import infer_candidate_strategy_profile
from ...domain.targets import _extract_target_codes_from_payload
from ..quality_reporting import normalize_quality_gate_result
from .normalize import (
    _materialize_backtest_metrics_contract,
    _normalize_symbol_list,
    _normalize_text,
    _strategy_payload_value,
)
from .policy import _SUPPLEMENTAL_STATISTICAL_FIELDS, _TARGET_ONLY_VALIDATION_FOCUSES
from .statistical import _evaluate_statistical_admission, _optional_metric_value

logger = logging.getLogger(__name__)


def _resolve_multiple_testing_panel(
    strategy: dict,
    profile: dict[str, Any],
    contract_snapshot: Optional[dict[str, Any]] = None,
) -> tuple[list[str], str]:
    payload = dict(strategy or {})
    contract = dict(contract_snapshot or {})
    research_task = dict(profile.get("research_task") or {})
    target_codes = _extract_target_codes_from_payload(payload)
    targeting = dict(contract.get("targeting") or {})
    stock_pool = dict(targeting.get("stock_pool") or {})
    candidate_provenance = dict(
        _strategy_payload_value(payload, "candidate_provenance") or payload.get("candidate_provenance") or {}
    )
    strategy_profile = dict(contract.get("strategy_profile") or {})
    if not strategy_profile:
        strategy_profile = infer_candidate_strategy_profile(payload, research_task=research_task)
    validation_focus = _normalize_text(profile.get("validation_focus"))
    if validation_focus in _TARGET_ONLY_VALIDATION_FOCUSES or len(target_codes) <= 1:
        return list(dict.fromkeys(target_codes)), "target_only"

    pool_symbols = _normalize_symbol_list(
        research_task.get("target_pool_symbols"),
        research_task.get("peer_symbols"),
        research_task.get("same_theme_symbols"),
        research_task.get("theme_members"),
        stock_pool.get("symbols"),
        stock_pool.get("codes"),
        candidate_provenance.get("peer_symbols"),
        limit=8,
    )
    if pool_symbols:
        return list(dict.fromkeys([*target_codes, *pool_symbols]))[:8], "task_pool"

    if (
        _normalize_text(strategy_profile.get("generator_mode")) in {"bulk_stock_matrix", "snapshot"}
        and len(target_codes) <= 2
    ):
        return list(dict.fromkeys(target_codes)), "target_only"

    return list(dict.fromkeys([*target_codes, "600519", "000858", "601318"]))[:6], "representative_fallback"


def _assign_statistical_metric(
    payload: dict[str, Any],
    audit: dict[str, Any],
    field_name: str,
    value: Any,
    source: str,
    *,
    override: bool = False,
) -> None:
    if value in (None, "", [], {}):
        return
    try:
        numeric = float(value)
    except (TypeError, ValueError) as _swallowed:
        logger.warning("measures: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
        return
    if not np.isfinite(numeric):
        return
    if not override and _optional_metric_value(payload, field_name) is not None:
        return
    payload[field_name] = numeric
    audit[field_name] = source


def _copy_statistical_fields(
    payload: dict[str, Any],
    audit: dict[str, Any],
    source_payload: Optional[dict[str, Any]],
    source_name: str,
) -> None:
    source = dict(source_payload or {})
    for field_name in _SUPPLEMENTAL_STATISTICAL_FIELDS:
        if field_name == "period_robustness":
            period_payload = dict(source.get("period_robustness") or {})
            if period_payload and not payload.get("period_robustness"):
                payload["period_robustness"] = period_payload
                audit["period_robustness"] = source_name
            continue
        if field_name in source:
            _assign_statistical_metric(
                payload,
                audit,
                field_name,
                source.get(field_name),
                source_name,
            )


def _copy_statistical_metric_records(
    payload: dict[str, Any],
    audit: dict[str, Any],
    source_payload: Optional[dict[str, Any]],
    source_name: str,
) -> None:
    source = dict(source_payload or {})
    for field_name in _SUPPLEMENTAL_STATISTICAL_FIELDS:
        if field_name not in source:
            continue
        record = source.get(field_name)
        record_payload = dict(record or {}) if isinstance(record, dict) else {}
        if record_payload and (
            record_payload.get("available") is False
            or record_payload.get("measurable") is False
            or record_payload.get("status") in {"missing", "unavailable", "unmeasurable"}
        ):
            payload[field_name] = None
            audit[field_name] = f"{source_name}.{field_name}:unavailable"
            continue
        value = record_payload.get("value") if record_payload else record
        derived = bool(record_payload.get("derived")) if record_payload else False
        record_source = str(record_payload.get("source") or "").strip()
        audit_source = f"{source_name}.{field_name}"
        if record_source:
            audit_source = f"{audit_source}:{record_source}"
        if derived and "derived" not in audit_source.lower():
            audit_source = f"{audit_source}_derived"
        if field_name == "period_robustness":
            period_payload = dict(value or {}) if isinstance(value, dict) else {}
            if period_payload and not payload.get("period_robustness"):
                payload["period_robustness"] = period_payload
                audit["period_robustness"] = audit_source
            continue
        _assign_statistical_metric(
            payload,
            audit,
            field_name,
            value,
            audit_source,
        )


def _build_statistical_gate_payload(
    strategy: dict,
    profile: dict[str, Any],
    *,
    gate_payload: Optional[dict[str, Any]] = None,
    backtest_metrics: Optional[dict[str, Any]] = None,
    validation_report: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    payload = dict(gate_payload or {})
    audit = dict(payload.get("metric_source_audit") or {})
    metrics = _materialize_backtest_metrics_contract(backtest_metrics)

    for source_name, source_payload in (
        ("gate_payload", gate_payload),
        ("backtest_metrics", metrics),
        ("factor_metrics", dict(metrics.get("factor_metrics") or {})),
        ("statistical_validation", dict(metrics.get("statistical_validation") or {})),
        ("validation", dict(metrics.get("validation") or {})),
    ):
        _copy_statistical_fields(payload, audit, source_payload, source_name)

    validation = dict(validation_report or {})
    walk_forward = dict(validation.get("walk_forward") or {})
    purged_kfold = dict(validation.get("purged_kfold") or {})
    bootstrap_ci = dict(validation.get("bootstrap_ci") or {})
    multiple_testing = dict(validation.get("multiple_testing") or {})
    statistical_metrics = dict(validation.get("statistical_metrics") or {})

    _assign_statistical_metric(
        payload,
        audit,
        "wf_ic_ir",
        _optional_metric_value(walk_forward, "oos_rank_ic_ir", "oos_ic_ir"),
        "validation_report.walk_forward",
    )
    _assign_statistical_metric(
        payload,
        audit,
        "pkf_ic",
        _optional_metric_value(purged_kfold, "oos_rank_ic_mean", "oos_ic_mean"),
        "validation_report.purged_kfold",
    )
    _assign_statistical_metric(
        payload,
        audit,
        "bootstrap_ci_lower",
        _optional_metric_value(bootstrap_ci, "ci_lower"),
        "validation_report.bootstrap_ci",
    )
    _copy_statistical_metric_records(
        payload,
        audit,
        statistical_metrics,
        "validation_report.statistical_metrics",
    )

    if _optional_metric_value(payload, "param_sensitivity") is None:
        stability = _optional_metric_value(metrics, "parameter_perturbation_trade_stability")
        if stability is not None:
            sensitivity = max(0.0, min(1.0, 1.0 - float(stability)))
            _assign_statistical_metric(
                payload,
                audit,
                "param_sensitivity",
                sensitivity,
                "backtest_metrics.parameter_perturbation_trade_stability_inverse",
            )

    deflated = dict(multiple_testing.get("deflated_sharpe") or {})
    pbo = dict(multiple_testing.get("pbo") or {})
    reality_check = dict(multiple_testing.get("white_reality_check") or {})
    spa = dict(multiple_testing.get("hansen_spa") or {})
    _assign_statistical_metric(
        payload,
        audit,
        "deflated_sharpe_ratio",
        _optional_metric_value(deflated, "dsr", "deflated_sharpe_ratio"),
        "validation_report.multiple_testing.deflated_sharpe",
    )
    _assign_statistical_metric(
        payload,
        audit,
        "pbo",
        _optional_metric_value(pbo, "pbo"),
        "validation_report.multiple_testing.pbo",
    )
    _assign_statistical_metric(
        payload,
        audit,
        "white_reality_check_pvalue",
        _optional_metric_value(reality_check, "p_value"),
        "validation_report.multiple_testing.white_reality_check",
    )
    _assign_statistical_metric(
        payload,
        audit,
        "hansen_spa_pvalue",
        _optional_metric_value(spa, "p_value"),
        "validation_report.multiple_testing.hansen_spa",
    )

    if audit:
        payload["metric_source_audit"] = audit
    return payload


# PR-C1: 补充缺失的 _run_statistical_gate 函数（修复 NameError）
async def _run_statistical_gate(
    db,
    strategy: dict,
    *,
    profile: dict = None,
    klass=None,
    gate_payload: Optional[dict[str, Any]] = None,
    backtest_metrics: Optional[dict[str, Any]] = None,
    validation_report: Optional[dict[str, Any]] = None,
) -> dict:
    """执行统计门禁评估（factor_rank_validation 路径）。

    调用 _evaluate_statistical_admission 并包装为标准 gate result。
    PR-R0: 修复 TypeError — 不再传 db=db/klass=klass（签名不接受），
    改为传入空 gate_payload（supplemental metrics 当前不可用时走默认 0 值）。
    """
    import inspect as _inspect

    profile = profile or {}
    gate_payload = _build_statistical_gate_payload(
        strategy,
        profile,
        gate_payload=gate_payload,
        backtest_metrics=backtest_metrics,
        validation_report=validation_report,
    )
    try:
        result = _evaluate_statistical_admission(
            strategy,
            profile,
            gate_payload,
        )
        if _inspect.isawaitable(result):
            result = await result
        normalized = normalize_quality_gate_result(result or {"passed": False, "reason": "empty_result"})
        if gate_payload.get("metric_source_audit"):
            normalized["metric_source_audit"] = dict(gate_payload.get("metric_source_audit") or {})
        return normalized
    except Exception as exc:
        return normalize_quality_gate_result(
            {
                "passed": False,
                "reason": f"statistical_gate_error: {type(exc).__name__}: {exc}",
                "warnings": [f"statistical_gate_exception:{type(exc).__name__}"],
            }
        )
