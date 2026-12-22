"""Translate semantic contract findings into candidate and gate fields."""

from __future__ import annotations

from typing import Any, Optional

from ...domain.constants import STRATEGY_FACTORY_EVIDENCE_CONTRACT_ENABLED
from ..quality_reporting import normalize_quality_gate_result
from ..semantic_contract import normalize_semantic_contract_fields

_SEMANTIC_CONTRACT_FIELDS = (
    "market_evidence_pack",
    "alpha_thesis",
    "template_dominance_score",
    "non_proxy_evidence_ratio",
    "direction_resolution",
    "confidence_calibration",
    "evidence_chain",
    "prediction_contract",
    "confidence_contract",
    "evidence_alignment_audit",
    "dsl_support_audit",
    "legacy_semantic_contract",
    "contradiction_count",
    "proxy_dependency_score",
)


def _semantic_contract_feature_enabled() -> bool:
    return bool(STRATEGY_FACTORY_EVIDENCE_CONTRACT_ENABLED)


def _assign_optional_payload(target: dict[str, Any], key: str, value: Any) -> None:
    if value not in (None, "", [], {}):
        target[key] = value


def _apply_candidate_semantic_contract(
    candidate: dict[str, Any], semantic_audit: Optional[dict[str, Any]]
) -> dict[str, Any]:
    payload = dict(candidate or {})
    semantic_fields = normalize_semantic_contract_fields(payload)
    if semantic_audit is not None:
        semantic_fields["evidence_alignment_audit"] = dict(semantic_audit or {})
        semantic_fields["legacy_semantic_contract"] = bool(semantic_audit.get("legacy_semantic_contract"))
        semantic_fields["contradiction_count"] = int(semantic_audit.get("contradiction_count") or 0)
        semantic_fields["proxy_dependency_score"] = semantic_audit.get("proxy_dependency_score")
    params = dict(payload.get("params") or {})
    for field_name in _SEMANTIC_CONTRACT_FIELDS:
        _assign_optional_payload(params, field_name, semantic_fields.get(field_name))
    payload["params"] = params
    for field_name in _SEMANTIC_CONTRACT_FIELDS:
        _assign_optional_payload(payload, field_name, semantic_fields.get(field_name))
    return payload


def _apply_semantic_contract_gate(
    gate: Optional[dict], semantic_audit: Optional[dict[str, Any]]
) -> dict[str, Any]:
    normalized_gate = normalize_quality_gate_result(gate)
    audit = dict(semantic_audit or {})
    if not audit:
        return normalized_gate
    for field_name in (
        "evidence_alignment_audit",
        "legacy_semantic_contract",
        "contradiction_count",
        "proxy_dependency_score",
    ):
        value = audit if field_name == "evidence_alignment_audit" else audit.get(field_name)
        _assign_optional_payload(normalized_gate, field_name, value)
    hard_fail_reasons = [
        str(reason or "").strip()
        for reason in list(audit.get("hard_fail_reasons") or [])
        if str(reason or "").strip()
    ]
    if hard_fail_reasons and bool(audit.get("using_new_contract")):
        existing_reasons = [
            str(reason or "").strip()
            for reason in list(normalized_gate.get("reasons") or [])
            if str(reason or "").strip()
        ]
        normalized_gate["passed"] = False
        normalized_gate["reasons"] = list(dict.fromkeys([*existing_reasons, *hard_fail_reasons]))
    return normalize_quality_gate_result(normalized_gate)
