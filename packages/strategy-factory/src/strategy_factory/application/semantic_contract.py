"""Semantic contract helpers for high-confidence candidate auditing."""
from __future__ import annotations

from typing import Any, Mapping, Optional

from .semantics.audit import audit_candidate_semantic_contract
from .semantics.confidence import synthesize_confidence_contract
from .semantics.dsl import inspect_strategy_dsl_support
from .semantics.evidence import build_candidate_evidence_records, build_signal_evidence_records
from .semantics.fields import (
    _EMPTY_VALUES,
    _as_dict,
    _candidate_value,
    _normalized_strategy_type,
    _safe_float,
    _safe_int,
)
from .semantics.prediction import (
    _build_default_evidence_chain,
    _build_default_prediction_contract,
    _contract_target_symbols,
    _default_horizon_days,
    _ensure_dsl_mapping,
    _ensure_trade_plan_nodes,
)
from .semantics.trade_plan import _backfill_trade_plan_claim_links


def normalize_semantic_contract_fields(candidate: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    payload = dict(candidate or {})
    evidence_chain = _as_dict(_candidate_value(payload, "evidence_chain"))
    prediction_contract = _as_dict(_candidate_value(payload, "prediction_contract"))
    confidence_contract = synthesize_confidence_contract(payload)
    evidence_alignment_audit = _as_dict(_candidate_value(payload, "evidence_alignment_audit"))
    dsl_support_audit = _as_dict(_candidate_value(payload, "dsl_support_audit"))
    legacy_semantic_contract = _candidate_value(payload, "legacy_semantic_contract")
    contradiction_count = _candidate_value(payload, "contradiction_count")
    proxy_dependency_score = _candidate_value(payload, "proxy_dependency_score")
    return {
        "evidence_chain": evidence_chain,
        "prediction_contract": prediction_contract,
        "confidence_contract": confidence_contract,
        "evidence_alignment_audit": evidence_alignment_audit,
        "dsl_support_audit": dsl_support_audit,
        "legacy_semantic_contract": bool(legacy_semantic_contract) if legacy_semantic_contract is not None else None,
        "contradiction_count": (
            _safe_int(contradiction_count)
            if contradiction_count is not None
            else None
        ),
        "proxy_dependency_score": (
            round(_safe_float(proxy_dependency_score), 4)
            if proxy_dependency_score is not None
            else None
        ),
    }


def _attach_semantic_fields(payload: dict[str, Any], fields: Mapping[str, Any]) -> dict[str, Any]:
    params = _as_dict(payload.get("params"))
    for key, value in dict(fields or {}).items():
        if value in _EMPTY_VALUES:
            continue
        payload[key] = value
        params[key] = value
    payload["params"] = params
    return payload


def ensure_candidate_semantic_contract(candidate: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Return a candidate with complete evidence, prediction, and confidence contracts.

    This is a deterministic factory-side backfill. It preserves explicit LLM or
    DSL contracts, and only fills the missing pieces needed for G3 to audit the
    candidate instead of treating absent contracts as absent evidence.
    """
    payload = dict(candidate or {})
    params = _as_dict(payload.get("params"))
    strategy_type = _normalized_strategy_type(payload) or "strategy"
    target_symbols = _contract_target_symbols(payload)
    horizon_days = _default_horizon_days(payload)

    trade_plan = _ensure_trade_plan_nodes(payload, strategy_type)
    evidence_chain = _as_dict(_candidate_value(payload, "evidence_chain"))
    prediction_contract = _as_dict(_candidate_value(payload, "prediction_contract"))
    if not evidence_chain:
        evidence_chain = _build_default_evidence_chain(
            payload,
            strategy_type=strategy_type,
            target_symbols=target_symbols,
            horizon_days=horizon_days,
        )
    if not prediction_contract:
        prediction_contract = _build_default_prediction_contract(
            payload,
            strategy_type=strategy_type,
            target_symbols=target_symbols,
            horizon_days=horizon_days,
        )
    confidence_contract = synthesize_confidence_contract(
        {
            **payload,
            "trade_plan": trade_plan,
            "evidence_chain": evidence_chain,
            "prediction_contract": prediction_contract,
        }
    )
    claim_to_trade_plan_map = _as_dict(_candidate_value(payload, "claim_to_trade_plan_map"))
    trade_plan, claim_to_trade_plan_map, claim_ids_backfilled = _backfill_trade_plan_claim_links(
        trade_plan,
        prediction_contract,
        claim_to_trade_plan_map,
    )
    dsl = _ensure_dsl_mapping(payload, trade_plan)
    confidence_contract = synthesize_confidence_contract(
        {
            **payload,
            "trade_plan": trade_plan,
            "dsl": dsl or _as_dict(_candidate_value(payload, "dsl")),
            "evidence_chain": evidence_chain,
            "prediction_contract": prediction_contract,
        }
    )

    payload = _attach_semantic_fields(
        payload,
        {
            "trade_plan": trade_plan,
            "dsl": dsl,
            "evidence_chain": evidence_chain,
            "prediction_contract": prediction_contract,
            "confidence_contract": confidence_contract,
            "claim_to_trade_plan_map": claim_to_trade_plan_map,
            "semantic_contract_claim_ids_backfilled": bool(claim_ids_backfilled),
            "semantic_contract_backfill_source": (
                "prediction_contract_claims" if claim_ids_backfilled else "none"
            ),
            "semantic_contract_backfilled": True,
        },
    )
    return payload


__all__ = [
    "audit_candidate_semantic_contract",
    "build_candidate_evidence_records",
    "build_signal_evidence_records",
    "ensure_candidate_semantic_contract",
    "inspect_strategy_dsl_support",
    "normalize_semantic_contract_fields",
    "synthesize_confidence_contract",
]
