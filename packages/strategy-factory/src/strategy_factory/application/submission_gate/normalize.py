"""Normalize evidence and semantic runtime fields without filling missing measurements."""

from __future__ import annotations

from typing import Any, Optional

from ...domain.strategy_profile import infer_candidate_strategy_profile
from ...domain.targets import (
    _extract_target_codes_from_payload,
    _normalize_research_task_contract,
)
from .policy import (
    _CORE_BACKTEST_METRIC_FIELDS,
    _PROXY_RUNTIME_FACTOR_TYPES,
    _TREND_EXECUTABLE_DSL_TYPES,
)


def _normalize_text(value: Any) -> str:
    return str(value or "").strip().lower()


def _is_trade_prediction_contract_observation_gap(
    *,
    status: str,
    reject_reasons: list[str],
    contract: Optional[dict[str, Any]] = None,
) -> bool:
    """Return True when a derived prediction contract is simply too sparse for admission.

    Explicit malformed contracts remain hard rejects. Derived contracts often have
    no direction/confidence yet; those should enter paper observation and gather
    forward evidence instead of blocking G3.
    """

    normalized_status = str(status or "").strip().lower()
    contract_payload = dict(contract or {})
    if normalized_status == "ready":
        return False
    if normalized_status in {"", "missing"} or not contract_payload:
        return False
    normalized_reasons = [
        str(item or "").strip().lower() for item in (reject_reasons or []) if str(item or "").strip()
    ]
    if not normalized_reasons:
        return False
    source = str(contract_payload.get("contract_source") or "").strip().lower()
    if source == "explicit":
        return False
    invalid_reasons = [reason for reason in normalized_reasons if reason.startswith("invalid:")]
    derived_missing_invalid = {"invalid:direction", "invalid:confidence"}
    if any(reason not in derived_missing_invalid for reason in invalid_reasons):
        return False
    derived_missing_fields = {"missing:direction", "missing:confidence"}
    missing_reasons = [reason for reason in normalized_reasons if reason.startswith("missing:")]
    if any(reason not in derived_missing_fields for reason in missing_reasons):
        return False
    return bool(
        any(reason in derived_missing_fields for reason in normalized_reasons)
        or any(reason in derived_missing_invalid for reason in normalized_reasons)
    )


def _normalize_symbol_list(*values: Any, limit: int = 12) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    stack = list(values)
    while stack:
        value = stack.pop(0)
        if isinstance(value, (list, tuple, set)):
            stack[:0] = list(value)
            continue
        token = str(value or "").strip()
        if not token or token in seen:
            continue
        seen.add(token)
        ordered.append(token)
        if len(ordered) >= limit:
            break
    return ordered


def _normalize_event_anchor_payload(*values: Any) -> dict[str, Any]:
    anchor: dict[str, Any] = {}
    for value in values:
        if not isinstance(value, dict):
            continue
        payload = dict(value or {})
        if not payload:
            continue
        anchor = {
            "source": _normalize_text(payload.get("source")) or None,
            "id": _strip_text(payload.get("id")) or None,
            "type": _normalize_text(payload.get("type")) or None,
            "strength": payload.get("strength"),
            "theme_code": _strip_text(payload.get("theme_code")) or None,
            "focus_industries": _normalize_string_list(payload.get("focus_industries"), limit=6),
            "target_symbols": _normalize_symbol_list(payload.get("target_symbols"), limit=12),
        }
        if any(
            anchor.get(key) not in (None, "", [], {})
            for key in ("source", "id", "type", "theme_code", "target_symbols")
        ):
            return anchor
    return {}


def _metric_value_present(value: Any) -> bool:
    return value not in (None, "", [], {})


def _set_metric_from_source(
    target: dict[str, Any],
    audit: dict[str, Any],
    field_name: str,
    value: Any,
    source: str,
    *,
    override: bool = False,
) -> None:
    if not _metric_value_present(value):
        return
    if not override and _metric_value_present(target.get(field_name)):
        return
    target[field_name] = value
    audit[field_name] = source


def _materialize_backtest_metrics_contract(backtest_metrics: Optional[dict[str, Any]]) -> dict[str, Any]:
    metrics = dict(backtest_metrics or {})
    contract = dict(metrics.get("backtest_metrics_contract") or {})
    contract_status = _normalize_text(
        metrics.get("backtest_metrics_contract_status") or contract.get("status")
    ) or ("present" if contract else "missing")
    metric_source_audit = dict(metrics.get("metric_source_audit") or {})
    flattened = dict(metrics)
    flattened["backtest_metrics_contract"] = contract
    flattened["backtest_metrics_contract_status"] = contract_status
    for field_name in _CORE_BACKTEST_METRIC_FIELDS:
        if _metric_value_present(flattened.get(field_name)):
            metric_source_audit.setdefault(field_name, "backtest_metrics")

    for source_name, source_payload in (
        ("backtest_metrics_contract", contract),
        ("event_window_metrics", dict(metrics.get("event_window_metrics") or {})),
        ("target_layer_metrics", dict(metrics.get("target_layer_metrics") or {})),
        ("combined_layer_metrics", dict(metrics.get("combined_layer_metrics") or {})),
    ):
        for field_name in _CORE_BACKTEST_METRIC_FIELDS:
            _set_metric_from_source(
                flattened,
                metric_source_audit,
                field_name,
                source_payload.get(field_name),
                source_name,
            )

    if not _metric_value_present(flattened.get("trade_count")) and _metric_value_present(
        flattened.get("trades_count")
    ):
        flattened["trade_count"] = flattened.get("trades_count")
        metric_source_audit["trade_count"] = metric_source_audit.get("trades_count", "trades_count_alias")
    if not _metric_value_present(flattened.get("trades_count")) and _metric_value_present(
        flattened.get("trade_count")
    ):
        flattened["trades_count"] = flattened.get("trade_count")
        metric_source_audit["trades_count"] = metric_source_audit.get("trade_count", "trade_count_alias")

    flattened["metric_source_audit"] = metric_source_audit
    return flattened


def _merge_authoritative_backtest_metrics(
    gate: Optional[dict[str, Any]],
    backtest_metrics: Optional[dict[str, Any]],
) -> dict[str, Any]:
    gate_payload = dict(gate or {})
    materialized = _materialize_backtest_metrics_contract(backtest_metrics)
    metric_source_audit = {
        **dict(materialized.get("metric_source_audit") or {}),
        **dict(gate_payload.get("metric_source_audit") or {}),
    }
    merged = dict(gate_payload)
    for field_name in _CORE_BACKTEST_METRIC_FIELDS:
        if _metric_value_present(materialized.get(field_name)):
            merged[field_name] = materialized.get(field_name)
            metric_source_audit[field_name] = (
                dict(materialized.get("metric_source_audit") or {}).get(field_name)
                or "materialized_backtest_metrics"
            )
        elif _metric_value_present(gate_payload.get(field_name)):
            metric_source_audit.setdefault(field_name, "gate_payload")
    merged["backtest_metrics_contract"] = dict(materialized.get("backtest_metrics_contract") or {})
    merged["backtest_metrics_contract_status"] = materialized.get("backtest_metrics_contract_status")
    merged["metric_source_audit"] = metric_source_audit
    return merged


def _resolve_submission_generator_mode(
    strategy: dict,
    *,
    research_task: Optional[dict[str, Any]] = None,
    contract_snapshot: Optional[dict[str, Any]] = None,
) -> str | None:
    normalized_task = _normalize_research_task_contract(
        dict(
            research_task
            or _strategy_payload_value(strategy, "research_task")
            or strategy.get("research_task")
            or {}
        )
    )
    candidate_provenance = dict(
        _strategy_payload_value(strategy, "candidate_provenance") or strategy.get("candidate_provenance") or {}
    )
    snapshot = dict(
        contract_snapshot
        or _strategy_payload_value(strategy, "candidate_contract_snapshot")
        or strategy.get("candidate_contract_snapshot")
        or {}
    )
    strategy_profile = dict(snapshot.get("strategy_profile") or {})
    if not strategy_profile:
        try:
            strategy_profile = infer_candidate_strategy_profile(strategy, research_task=normalized_task)
        except Exception:
            strategy_profile = {}
    explicit_generator_mode = (
        str(
            _strategy_payload_value(strategy, "generator_mode")
            or strategy.get("generator_mode")
            or candidate_provenance.get("generator_mode")
            or normalized_task.get("generator_mode")
            or normalized_task.get("generator_type")
            or ""
        )
        .strip()
        .lower()
    )
    had_explicit_research_task = bool(
        _strategy_payload_value(strategy, "had_explicit_research_task", strategy.get("research_task"))
    )
    generator_mode = (
        explicit_generator_mode or str(strategy_profile.get("generator_mode") or "").strip().lower() or None
    )
    if generator_mode == "snapshot" and not explicit_generator_mode and not had_explicit_research_task:
        generator_mode = "rule"
    return generator_mode


def _strategy_payload_value(strategy: dict, key: str, default: Any = None) -> Any:
    if key in strategy and strategy.get(key) is not None:
        return strategy.get(key)
    params = dict(strategy.get("params") or {})
    if key in params and params.get(key) is not None:
        return params.get(key)
    return default


def _resolve_semantic_runtime_context(strategy: dict, gate: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    payload = dict(strategy or {})
    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    target_codes = _extract_target_codes_from_payload(payload)
    single_name_trend = strategy_type in _TREND_EXECUTABLE_DSL_TYPES and len(target_codes) == 1
    evidence_chain = dict(_strategy_payload_value(payload, "evidence_chain") or {})
    prediction_contract = dict(_strategy_payload_value(payload, "prediction_contract") or {})
    confidence_contract = dict(_strategy_payload_value(payload, "confidence_contract") or {})
    trade_prediction_contract_status = (
        str(_strategy_payload_value(payload, "trade_prediction_contract_status") or "").strip().lower()
    )
    trade_prediction_contract_missing_fields = _normalize_string_list(
        _strategy_payload_value(payload, "trade_prediction_contract_missing_fields", []),
        limit=16,
    )
    trade_prediction_contract_reject_reasons = _normalize_string_list(
        _strategy_payload_value(payload, "trade_prediction_contract_reject_reasons", []),
        limit=32,
    )
    trade_prediction_contract = dict(_strategy_payload_value(payload, "trade_prediction_contract", {}) or {})
    trade_prediction_contract_hash = str(
        _strategy_payload_value(payload, "trade_prediction_contract_hash") or ""
    ).strip()
    trade_prediction_contract_observation_gap = _is_trade_prediction_contract_observation_gap(
        status=trade_prediction_contract_status or "missing",
        reject_reasons=trade_prediction_contract_reject_reasons,
        contract=trade_prediction_contract,
    )
    semantic_contract_missing_fields: list[str] = []
    if strategy_type in (_TREND_EXECUTABLE_DSL_TYPES | _PROXY_RUNTIME_FACTOR_TYPES):
        if not evidence_chain:
            semantic_contract_missing_fields.append("evidence_chain")
        if not prediction_contract:
            semantic_contract_missing_fields.append("prediction_contract")
        if not confidence_contract:
            semantic_contract_missing_fields.append("confidence_contract")
    instrument_profile = dict(_strategy_payload_value(payload, "instrument_profile") or {})
    measurement_source = (
        str(instrument_profile.get("measurement_source") or "default_board_profile").strip().lower()
        or "default_board_profile"
    )
    measured_profile_complete = bool(instrument_profile.get("measured_profile_complete"))
    runtime_family_data_source = (
        str(
            _strategy_payload_value(payload, "runtime_family_data_source")
            or ("price_proxy_runtime" if strategy_type in _PROXY_RUNTIME_FACTOR_TYPES else "market_data_runtime")
        )
        .strip()
        .lower()
        or None
    )
    proxy_runtime_used = bool(_strategy_payload_value(payload, "proxy_runtime_used")) or (
        strategy_type in _PROXY_RUNTIME_FACTOR_TYPES and runtime_family_data_source != "fundamental_runtime"
    )
    semantic_runtime_match = (
        bool(_strategy_payload_value(payload, "semantic_runtime_match"))
        if _strategy_payload_value(payload, "semantic_runtime_match") is not None
        else not proxy_runtime_used
    )
    default_profile_not_allowed = single_name_trend and (
        measurement_source == "default_board_profile" or not measured_profile_complete
    )
    execution_readiness_tier = (
        str(
            _strategy_payload_value(payload, "execution_readiness_tier")
            or (
                "missing_executable_contract"
                if single_name_trend
                and str(_strategy_payload_value(payload, "execution_semantic_mode") or "").strip().lower()
                != "compiled_dsl"
                else "observe_diagnostic_only"
                if proxy_runtime_used or default_profile_not_allowed or semantic_contract_missing_fields
                else "formal_runtime_ready"
            )
        )
        .strip()
        .lower()
        or None
    )
    diagnostic_only = bool(_strategy_payload_value(payload, "diagnostic_only")) or bool(
        proxy_runtime_used
        or default_profile_not_allowed
        or semantic_contract_missing_fields
        or execution_readiness_tier == "observe_diagnostic_only"
    )
    hard_fail_reasons: list[str] = []
    if semantic_contract_missing_fields:
        hard_fail_reasons.append("final_strategy_missing_semantic_contract")
    if proxy_runtime_used:
        hard_fail_reasons.extend(
            [
                "runtime_family_semantic_mismatch",
                "proxy_runtime_not_allowed_for_formal_incubation",
            ]
        )
    if default_profile_not_allowed:
        hard_fail_reasons.append("default_profile_not_allowed_for_single_name_runtime")
    if not semantic_runtime_match and "runtime_family_semantic_mismatch" not in hard_fail_reasons:
        hard_fail_reasons.append("runtime_family_semantic_mismatch")
    if bool(dict(gate or {}).get("execution_semantic_gap")):
        hard_fail_reasons.append("execution_semantic_gap")
    if trade_prediction_contract_status != "ready" and not trade_prediction_contract_observation_gap:
        hard_fail_reasons.append("trade_prediction_contract_not_ready")
    return {
        "semantic_contract_missing_fields": semantic_contract_missing_fields,
        "semantic_runtime_match": semantic_runtime_match,
        "runtime_family_data_source": runtime_family_data_source,
        "proxy_runtime_used": proxy_runtime_used,
        "diagnostic_only": diagnostic_only,
        "execution_readiness_tier": execution_readiness_tier,
        "measurement_source": measurement_source,
        "measured_profile_complete": measured_profile_complete,
        "default_profile_not_allowed": default_profile_not_allowed,
        "trade_prediction_contract_status": trade_prediction_contract_status or "missing",
        "trade_prediction_contract_missing_fields": trade_prediction_contract_missing_fields,
        "trade_prediction_contract_reject_reasons": trade_prediction_contract_reject_reasons,
        "trade_prediction_contract_observation_gap": trade_prediction_contract_observation_gap,
        "trade_prediction_contract_hash": trade_prediction_contract_hash or None,
        "hard_fail_reasons": list(dict.fromkeys(hard_fail_reasons)),
    }


def _normalize_boolish(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    token = _normalize_text(value)
    if token in {"1", "true", "yes", "on", "required", "must"}:
        return True
    if token in {"0", "false", "no", "off", "optional"}:
        return False
    return bool(default)


def _normalize_string_list(*values: Any, limit: int = 8) -> list[str]:
    items: list[str] = []

    def visit(value: Any) -> None:
        if value in (None, "", [], {}):
            return
        if isinstance(value, dict):
            for key in ("source", "name", "value"):
                if value.get(key) not in (None, "", [], {}):
                    visit(value.get(key))
            return
        if isinstance(value, (list, tuple, set)):
            for item in value:
                visit(item)
            return
        token = str(value or "").strip()
        if not token:
            return
        if token not in items:
            items.append(token)

    for value in values:
        visit(value)
    return items[: max(1, int(limit or 8))]


def _strip_text(value: Any) -> str:
    return str(value or "").strip()


def _review_decision_rank(value: Any) -> int:
    token = _normalize_text(value)
    if token == "reject":
        return 3
    if token == "revise":
        return 2
    if token == "pending":
        return 1
    return 0


def _merge_review_decision(*values: Any) -> str:
    resolved = "pass"
    rank = -1
    for value in values:
        token = _normalize_text(value) or "pass"
        token_rank = _review_decision_rank(token)
        if token_rank > rank:
            resolved = token
            rank = token_rank
    return resolved
