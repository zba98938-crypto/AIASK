"""主张的时间一致性、领先性和市场状态审计。"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from .fields import (
    _AMBIGUOUS_REGIME_TOKENS,
    _EMPTY_VALUES,
    _TREND_EXECUTABLE_DSL_TYPES,
    _as_dict,
    _as_list,
    _normalized_source_type,
    _safe_int,
    _string,
)


def _direction_bucket(value: Any) -> Optional[str]:
    token = _string(value).lower()
    if not token:
        return None
    if any(word in token for word in ("up", "long", "bull", "buy", "rise", "rebound")):
        return "up"
    if any(word in token for word in ("down", "short", "bear", "sell", "fall", "drop")):
        return "down"
    return None


def _condition_contains_compare_op(node: Any, ops: set[str]) -> bool:
    if node in _EMPTY_VALUES:
        return False
    if isinstance(node, Mapping):
        payload = dict(node)
        op = _string(payload.get("op")).lower()
        if op in ops:
            return True
        if "all" in payload:
            return any(_condition_contains_compare_op(item, ops) for item in _as_list(payload.get("all")))
        if "any" in payload:
            return any(_condition_contains_compare_op(item, ops) for item in _as_list(payload.get("any")))
        if "not" in payload:
            return _condition_contains_compare_op(payload.get("not"), ops)
        return any(_condition_contains_compare_op(item, ops) for item in payload.values())
    if isinstance(node, list):
        return any(_condition_contains_compare_op(item, ops) for item in node)
    return False


def _has_unquantified_regime_language(text: str) -> bool:
    normalized = _string(text).lower()
    if not normalized:
        return False
    if any(ch.isdigit() for ch in normalized):
        return False
    if any(symbol in normalized for symbol in (">", "<", ">=", "<=", "%")):
        return False
    return any(token in normalized for token in _AMBIGUOUS_REGIME_TOKENS)


def _audit_lagging_entry_without_lead_evidence(
    *,
    strategy_type: Optional[str],
    claims: list[dict[str, Any]],
    evidences: list[dict[str, Any]],
    trade_plan: Mapping[str, Any],
    dsl: Mapping[str, Any],
) -> dict[str, Any]:
    if strategy_type not in _TREND_EXECUTABLE_DSL_TYPES:
        return {
            "applies": False,
            "status": "not_applicable",
            "lagging_entry_detected": False,
            "lead_evidence_count": 0,
            "reasons": [],
        }
    entry_node = _as_dict(trade_plan.get("entry"))
    entry_text = " ".join(
        [
            _string(entry_node.get("summary")),
            _string(entry_node.get("entry_bias")),
            _string(entry_node.get("setup")),
            _string(entry_node.get("trigger")),
            _string(entry_node.get("condition")),
            _string(trade_plan.get("entry_bias")),
        ]
    ).lower()
    lagging_entry_detected = _condition_contains_compare_op(
        dsl.get("entry"),
        {"cross_above", "cross_below"},
    ) or any(
        token in entry_text
        for token in ("golden cross", "death cross", "cross", "金叉", "死叉", "confirmation", "确认", "上穿", "下穿")
    )

    lead_evidence_count = 0
    for evidence in evidences:
        source_type = _normalized_source_type(evidence.get("source_type"))
        if source_type not in {"price_action", "technical", "volume", "kline"}:
            lead_evidence_count += 1
            continue
        if _string(evidence.get("event_type")) or _string(evidence.get("doc_uid")) or _string(evidence.get("headline_label_id")):
            lead_evidence_count += 1
            continue
        support_metric = _string(evidence.get("support_metric")).lower()
        if support_metric and support_metric not in {"price", "close", "volume"}:
            lead_evidence_count += 1

    claim_failure_condition_count = sum(1 for claim in claims if _string(claim.get("failure_condition")))
    reasons: list[str] = []
    if lagging_entry_detected and lead_evidence_count <= 0:
        reasons.append("lagging_entry_has_no_lead_evidence")
    if lagging_entry_detected and claim_failure_condition_count <= 0:
        reasons.append("lagging_entry_claim_missing_failure_condition")
    status = "failed" if reasons else "passed"
    return {
        "applies": True,
        "status": status,
        "lagging_entry_detected": lagging_entry_detected,
        "lead_evidence_count": lead_evidence_count,
        "claim_failure_condition_count": claim_failure_condition_count,
        "reasons": reasons,
    }


def _audit_temporal_coherence(
    *,
    claims: list[dict[str, Any]],
    holding_horizon: Mapping[str, Any],
    risk_rules: Mapping[str, Any],
    rebalance_rule: Mapping[str, Any],
    trade_plan: Mapping[str, Any],
) -> dict[str, Any]:
    expected_horizons = [
        _safe_int(item.get("expected_horizon"))
        for item in claims
        if _safe_int(item.get("expected_horizon")) > 0
    ]
    max_claim_horizon = max(expected_horizons, default=0)
    min_claim_horizon = min(expected_horizons, default=0) if expected_horizons else 0
    max_holding_days = max(
        _safe_int(holding_horizon.get("max_days")),
        _safe_int(risk_rules.get("max_holding_days")),
        0,
    )
    rebalance_interval_days = _safe_int(
        rebalance_rule.get("frequency_days")
        or rebalance_rule.get("rebalance_interval_days")
    )
    signal_validity_days = _safe_int(
        _as_dict(trade_plan.get("entry")).get("signal_validity_days")
        or trade_plan.get("signal_validity_days")
    )

    reasons: list[str] = []
    if max_claim_horizon > 0 and max_holding_days > 0 and max_claim_horizon > max_holding_days:
        reasons.append("claim_expected_horizon_exceeds_holding_horizon")
    if min_claim_horizon > 0 and rebalance_interval_days > 0 and rebalance_interval_days > max(min_claim_horizon, max_holding_days or min_claim_horizon):
        reasons.append("rebalance_interval_exceeds_claim_horizon")
    if signal_validity_days > 0 and max_holding_days > 0 and signal_validity_days > max_holding_days:
        reasons.append("signal_validity_exceeds_holding_horizon")

    return {
        "status": "failed" if reasons else "passed",
        "reasons": reasons,
        "max_claim_horizon": max_claim_horizon or None,
        "min_claim_horizon": min_claim_horizon or None,
        "max_holding_days": max_holding_days or None,
        "rebalance_interval_days": rebalance_interval_days or None,
        "signal_validity_days": signal_validity_days or None,
    }


def _audit_ambiguous_regime_condition(
    *,
    market_regime_assumption: Mapping[str, Any],
    regime_filter_contract: Mapping[str, Any],
) -> dict[str, Any]:
    payload = _as_dict(market_regime_assumption)
    quantified_filters = _as_list(
        regime_filter_contract.get("filters")
        or regime_filter_contract.get("quantified_filters")
        or payload.get("quantified_filters")
        or payload.get("conditions")
    )
    ambiguous_fields: list[str] = []
    for field_name in ("summary", "preferred_regime", "avoid_regime", "regime_note", "avoid_note"):
        if _has_unquantified_regime_language(_string(payload.get(field_name))):
            ambiguous_fields.append(field_name)
    reasons: list[str] = []
    if ambiguous_fields and not quantified_filters:
        reasons.append("ambiguous_regime_condition_not_allowed")
    return {
        "status": "failed" if reasons else "passed",
        "ambiguous_fields": ambiguous_fields,
        "quantified_filter_count": len(quantified_filters),
        "reasons": reasons,
    }
