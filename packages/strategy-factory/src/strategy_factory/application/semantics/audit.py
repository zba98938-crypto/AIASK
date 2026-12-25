"""候选主张、证据和交易计划的完整性判定。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

from .coherence import (
    _audit_ambiguous_regime_condition,
    _audit_lagging_entry_without_lead_evidence,
    _audit_temporal_coherence,
    _direction_bucket,
)
from .dsl import _collect_trade_plan_node_refs, inspect_strategy_dsl_support
from .fields import (
    _as_dict,
    _as_list,
    _candidate_value,
    _coerce_iso_ts,
    _dedup_strings,
    _normalize_conflict_resolution_rule,
    _normalized_source_type,
    _normalized_strategy_type,
    _safe_float,
    _safe_int,
    _string,
)


def _normalize_evidences(evidence_chain: Mapping[str, Any]) -> list[dict[str, Any]]:
    evidences = []
    for item in _as_list(evidence_chain.get("evidences")):
        payload = _as_dict(item)
        evidence_id = _string(payload.get("evidence_id") or payload.get("id"))
        if not evidence_id:
            continue
        evidences.append(
            {
                **payload,
                "evidence_id": evidence_id,
                "source_type": _string(payload.get("source_type")) or None,
                "direction": _string(payload.get("direction")).lower() or None,
                "horizon_days": (
                    _safe_int(payload.get("horizon_days"))
                    if payload.get("horizon_days") is not None
                    else None
                ),
                "raw_confidence": (
                    round(_safe_float(payload.get("raw_confidence")), 4)
                    if payload.get("raw_confidence") is not None
                    else None
                ),
                "calibrated_confidence": (
                    round(_safe_float(payload.get("calibrated_confidence")), 4)
                    if payload.get("calibrated_confidence") is not None
                    else None
                ),
                "proxy_only": bool(payload.get("proxy_only")),
                "event_type": _string(payload.get("event_type")) or None,
                "summary": _string(payload.get("summary")) or None,
                "doc_uid": _string(payload.get("doc_uid")) or None,
                "headline_label_id": _string(payload.get("headline_label_id")) or None,
                "freshness_ts": _coerce_iso_ts(payload.get("freshness_ts")),
                "support_metric": payload.get("support_metric"),
                "target_symbols": [
                    _string(symbol)
                    for symbol in _as_list(payload.get("target_symbols"))
                    if _string(symbol)
                ],
            }
        )
    return evidences


def _normalize_claims(prediction_contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    claims = []
    for item in _as_list(prediction_contract.get("claims")):
        payload = _as_dict(item)
        claim_id = _string(payload.get("claim_id") or payload.get("id"))
        if not claim_id:
            continue
        claims.append(
            {
                **payload,
                "claim_id": claim_id,
                "evidence_ids": _dedup_strings(
                    [
                        _string(value)
                        for value in _as_list(payload.get("evidence_ids"))
                    ]
                ),
                "expected_move": _string(payload.get("expected_move")).lower() or None,
                "expected_horizon": (
                    _safe_int(payload.get("expected_horizon"))
                    if payload.get("expected_horizon") is not None
                    else None
                ),
                "conflict_resolution_rule": _normalize_conflict_resolution_rule(
                    payload.get("conflict_resolution_rule")
                ),
            }
        )
    return claims


def _normalized_trade_plan_nodes(trade_plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []

    def _append_node(node: Mapping[str, Any], *, phase: Optional[str] = None, index: int = 0) -> None:
        payload = _as_dict(node)
        if not payload:
            return
        node_id = _string(
            payload.get("node_id")
            or payload.get("plan_node_id")
            or payload.get("trade_plan_node_id")
            or payload.get("id")
        ) or f"{phase or 'node'}_{index}"
        claim_ids = _dedup_strings(_as_list(payload.get("claim_ids")))
        evidence_ids = _dedup_strings(_as_list(payload.get("evidence_ids")))
        nodes.append(
            {
                **payload,
                "node_id": node_id,
                "phase": phase or _string(payload.get("phase")).lower() or "node",
                "claim_ids": claim_ids,
                "evidence_ids": evidence_ids,
            }
        )

    entry = _as_dict(trade_plan.get("entry"))
    exit_payload = _as_dict(trade_plan.get("exit"))
    if entry:
        _append_node(entry, phase="entry")
    if exit_payload:
        _append_node(exit_payload, phase="exit")

    for phase in ("entries", "exits", "nodes", "steps"):
        for index, item in enumerate(_as_list(trade_plan.get(phase))):
            node_phase = "entry" if phase == "entries" else "exit" if phase == "exits" else phase
            _append_node(_as_dict(item), phase=node_phase, index=index)

    if not nodes and trade_plan:
        _append_node(trade_plan, phase="node")
    return nodes


@dataclass
class _ReferenceAudit:
    claim_missing_evidence_ids: int = 0
    claim_missing_evidence_refs: int = 0
    mapped_claims: int = 0
    contradiction_count: int = 0
    conflicting_claim_count: int = 0
    conflict_resolution_rule_missing_count: int = 0
    proxy_claim_count: int = 0
    proxy_only_event_claim_count: int = 0
    referenced_evidence_count: int = 0
    trade_plan_missing_claim_ids: int = 0
    trade_plan_missing_evidence_refs: int = 0


def _audit_references(
    claims, evidence_by_id, trade_plan_nodes, *, contract_conflict_resolution_rule,
    using_new_contract: bool, event_driven_strategy: bool,
) -> _ReferenceAudit:
    counts = _ReferenceAudit()
    for claim in claims:
        evidence_ids = list(claim.get("evidence_ids") or [])
        if not evidence_ids:
            counts.claim_missing_evidence_ids += 1
            continue
        counts.mapped_claims += 1
        counts.referenced_evidence_count += len(evidence_ids)
        evidence_refs = [evidence_by_id.get(evidence_id) for evidence_id in evidence_ids]
        if any(item is None for item in evidence_refs):
            counts.claim_missing_evidence_refs += sum(1 for item in evidence_refs if item is None)
        expected_direction = _direction_bucket(claim.get("expected_move"))
        claim_conflict_resolution_rule = (
            claim.get("conflict_resolution_rule") or contract_conflict_resolution_rule
        )
        resolved_evidence_refs = [item for item in evidence_refs if item is not None]
        if resolved_evidence_refs and all(bool(_as_dict(item).get("proxy_only")) for item in resolved_evidence_refs):
            counts.proxy_claim_count += 1
        if (
            event_driven_strategy
            and resolved_evidence_refs
            and all(bool(_as_dict(item).get("proxy_only")) for item in resolved_evidence_refs)
            and all(
                _normalized_source_type(_as_dict(item).get("source_type")) in {"news", "sentiment"}
                for item in resolved_evidence_refs
            )
        ):
            counts.proxy_only_event_claim_count += 1

        direction_buckets = [
            _direction_bucket(_as_dict(evidence).get("direction"))
            for evidence in resolved_evidence_refs
        ]
        same_direction_count = 0
        opposite_direction_count = 0
        non_null_direction_buckets = [direction for direction in direction_buckets if direction]
        if expected_direction:
            same_direction_count = sum(1 for direction in non_null_direction_buckets if direction == expected_direction)
            opposite_direction_count = sum(1 for direction in non_null_direction_buckets if direction != expected_direction)
            if same_direction_count > 0 and opposite_direction_count > 0:
                counts.conflicting_claim_count += 1
                if not claim_conflict_resolution_rule:
                    counts.conflict_resolution_rule_missing_count += 1
            elif opposite_direction_count > 0 and same_direction_count <= 0:
                counts.contradiction_count += 1
        elif len(set(non_null_direction_buckets)) > 1:
            counts.conflicting_claim_count += 1
            if not claim_conflict_resolution_rule:
                counts.conflict_resolution_rule_missing_count += 1

    claim_id_set = {item.get("claim_id") for item in claims if item.get("claim_id")}
    for node in trade_plan_nodes:
        claim_ids = [claim_id for claim_id in list(node.get("claim_ids") or []) if claim_id]
        evidence_ids = [evidence_id for evidence_id in list(node.get("evidence_ids") or []) if evidence_id]
        if using_new_contract and not claim_ids:
            counts.trade_plan_missing_claim_ids += 1
        if claim_ids and any(claim_id not in claim_id_set for claim_id in claim_ids):
            counts.trade_plan_missing_claim_ids += sum(1 for claim_id in claim_ids if claim_id not in claim_id_set)
        if evidence_ids and any(evidence_id not in evidence_by_id for evidence_id in evidence_ids):
            counts.trade_plan_missing_evidence_refs += sum(1 for evidence_id in evidence_ids if evidence_id not in evidence_by_id)
    return counts


def _mapped_rules(dsl, trade_plan_nodes, trade_plan) -> tuple[bool, bool]:
    dsl_entry_refs = _collect_trade_plan_node_refs(dsl.get("entry"))
    dsl_exit_refs = _collect_trade_plan_node_refs(dsl.get("exit"))
    available_entry_nodes = {
        node.get("node_id")
        for node in trade_plan_nodes
        if str(node.get("phase") or "").lower() in {"entry", "entries"}
    }
    available_exit_nodes = {
        node.get("node_id")
        for node in trade_plan_nodes
        if str(node.get("phase") or "").lower() in {"exit", "exits"}
    }
    dsl_entry_mapped = bool(dsl.get("entry")) and (
        bool(available_entry_nodes and set(dsl_entry_refs).intersection(available_entry_nodes))
        or bool(_as_dict(trade_plan.get("entry")))
    )
    dsl_exit_mapped = bool(dsl.get("exit")) and (
        bool(available_exit_nodes and set(dsl_exit_refs).intersection(available_exit_nodes))
        or bool(_as_dict(trade_plan.get("exit")))
    )
    return dsl_entry_mapped, dsl_exit_mapped


def audit_candidate_semantic_contract(candidate: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    payload = dict(candidate or {})
    strategy_type = _normalized_strategy_type(payload)
    evidence_chain = _as_dict(_candidate_value(payload, "evidence_chain"))
    prediction_contract = _as_dict(_candidate_value(payload, "prediction_contract"))
    confidence_contract = _as_dict(_candidate_value(payload, "confidence_contract"))
    trade_plan = _as_dict(_candidate_value(payload, "trade_plan"))
    dsl = _as_dict(_candidate_value(payload, "dsl"))
    dsl_required_for_audit = bool(_candidate_value(payload, "dsl_required")) or bool(dsl.get("entry") or dsl.get("exit"))
    holding_horizon = _as_dict(_candidate_value(payload, "holding_horizon"))
    risk_rules = _as_dict(_candidate_value(payload, "risk_rules"))
    rebalance_rule = _as_dict(_candidate_value(payload, "rebalance_rule"))
    market_regime_assumption = _as_dict(_candidate_value(payload, "market_regime_assumption"))
    regime_filter_contract = _as_dict(_candidate_value(payload, "regime_filter_contract"))
    research_task = _as_dict(_candidate_value(payload, "research_task"))
    event_context = _as_dict(_candidate_value(payload, "event_context"))
    dsl_support_audit = _as_dict(
        _candidate_value(payload, "dsl_support_audit")
    ) or inspect_strategy_dsl_support(dsl)

    evidences = _normalize_evidences(evidence_chain)
    evidence_by_id = {item["evidence_id"]: item for item in evidences}
    claims = _normalize_claims(prediction_contract)
    trade_plan_nodes = _normalized_trade_plan_nodes(trade_plan)
    contract_conflict_resolution_rule = _normalize_conflict_resolution_rule(
        prediction_contract.get("conflict_resolution_rule")
        or confidence_contract.get("conflict_resolution_rule")
    )

    using_new_contract = bool(prediction_contract)
    legacy_semantic_contract = not using_new_contract
    event_driven_strategy = (
        _string(research_task.get("task_source")).lower() == "event_driven"
        or bool(research_task.get("event_id"))
        or bool(event_context)
    )
    counts = _audit_references(
        claims, evidence_by_id, trade_plan_nodes,
        contract_conflict_resolution_rule=contract_conflict_resolution_rule,
        using_new_contract=using_new_contract, event_driven_strategy=event_driven_strategy,
    )
    dsl_entry_mapped, dsl_exit_mapped = _mapped_rules(dsl, trade_plan_nodes, trade_plan)
    claim_alignment_ratio = round(counts.mapped_claims / max(1, len(claims)), 4) if claims else 0.0
    trade_plan_claim_ratio = round(
        sum(1 for node in trade_plan_nodes if node.get("claim_ids")) / max(1, len(trade_plan_nodes)),
        4,
    ) if trade_plan_nodes else 0.0
    dsl_mapping_ratio = round(
        (
            (1.0 if dsl_entry_mapped else 0.0)
            + (1.0 if dsl_exit_mapped else 0.0)
        ) / 2.0,
        4,
    ) if dsl.get("entry") or dsl.get("exit") else 0.0
    proxy_dependency_score = round(counts.proxy_claim_count / max(1, counts.mapped_claims), 4) if counts.mapped_claims else 0.0
    applicable_alignment_scores = [claim_alignment_ratio, trade_plan_claim_ratio]
    if dsl_required_for_audit:
        applicable_alignment_scores.append(dsl_mapping_ratio)
    evidence_alignment_score = round(
        sum(applicable_alignment_scores) / max(1, len(applicable_alignment_scores)),
        4,
    ) if using_new_contract else 0.0
    semantic_integrity_score = round(
        max(0.0, evidence_alignment_score - min(0.5, counts.contradiction_count * 0.25)),
        4,
    ) if using_new_contract else 0.0
    lagging_entry_audit = _audit_lagging_entry_without_lead_evidence(
        strategy_type=strategy_type,
        claims=claims,
        evidences=evidences,
        trade_plan=trade_plan,
        dsl=dsl,
    )
    temporal_coherence_audit = _audit_temporal_coherence(
        claims=claims,
        holding_horizon=holding_horizon,
        risk_rules=risk_rules,
        rebalance_rule=rebalance_rule,
        trade_plan=trade_plan,
    )
    ambiguous_regime_condition_audit = _audit_ambiguous_regime_condition(
        market_regime_assumption=market_regime_assumption,
        regime_filter_contract=regime_filter_contract,
    )

    hard_fail_reasons: list[str] = []
    if using_new_contract and counts.claim_missing_evidence_ids > 0:
        hard_fail_reasons.append("prediction_contract_claim_missing_evidence_ids")
    if using_new_contract and counts.conflict_resolution_rule_missing_count > 0:
        hard_fail_reasons.append("prediction_contract_conflict_resolution_rule_missing")
    if using_new_contract and counts.trade_plan_missing_claim_ids > 0:
        hard_fail_reasons.append("trade_plan_node_missing_claim_ids")
    if using_new_contract and dsl_required_for_audit and not dsl_entry_mapped:
        hard_fail_reasons.append("dsl_entry_not_mapped_to_trade_plan")
    if using_new_contract and dsl_required_for_audit and not dsl_exit_mapped:
        hard_fail_reasons.append("dsl_exit_not_mapped_to_trade_plan")
    if using_new_contract and counts.contradiction_count > 0:
        hard_fail_reasons.append("semantic_contract_contradiction_detected")
    if using_new_contract and counts.proxy_only_event_claim_count > 0:
        hard_fail_reasons.append("proxy_only_event_evidence_not_allowed")
    if using_new_contract and dsl_required_for_audit and _safe_int(dsl_support_audit.get("unsupported_rule_count"), 0) > 0:
        hard_fail_reasons.append("dsl_contains_unsupported_rules")
    if using_new_contract and lagging_entry_audit.get("status") == "failed":
        hard_fail_reasons.append("lagging_entry_without_lead_evidence")
    if using_new_contract and temporal_coherence_audit.get("status") == "failed":
        hard_fail_reasons.append("temporal_coherence_audit_failed")
    if using_new_contract and ambiguous_regime_condition_audit.get("status") == "failed":
        hard_fail_reasons.append("ambiguous_regime_condition_not_allowed")

    alignment_status = "legacy" if legacy_semantic_contract else "aligned"
    if using_new_contract and hard_fail_reasons:
        alignment_status = "failed"
    elif using_new_contract and evidence_alignment_score < 0.75:
        alignment_status = "partial"

    return {
        "using_new_contract": using_new_contract,
        "legacy_semantic_contract": legacy_semantic_contract,
        "evidence_count": len(evidences),
        "claim_count": len(claims),
        "trade_plan_node_count": len(trade_plan_nodes),
        "claim_alignment_ratio": claim_alignment_ratio,
        "trade_plan_claim_ratio": trade_plan_claim_ratio,
        "dsl_mapping_ratio": dsl_mapping_ratio,
        "evidence_alignment_score": evidence_alignment_score,
        "semantic_integrity_score": semantic_integrity_score,
        "proxy_dependency_score": proxy_dependency_score,
        "contradiction_count": counts.contradiction_count,
        "conflicting_claim_count": counts.conflicting_claim_count,
        "conflict_resolution_rule_missing_count": counts.conflict_resolution_rule_missing_count,
        "unsupported_rule_count": _safe_int(dsl_support_audit.get("unsupported_rule_count"), 0),
        "dsl_support_audit": dsl_support_audit,
        "proxy_only_event_claim_count": counts.proxy_only_event_claim_count,
        "event_driven_strategy": event_driven_strategy,
        "claim_missing_evidence_ids": counts.claim_missing_evidence_ids,
        "claim_missing_evidence_refs": counts.claim_missing_evidence_refs,
        "trade_plan_missing_claim_ids": counts.trade_plan_missing_claim_ids,
        "trade_plan_missing_evidence_refs": counts.trade_plan_missing_evidence_refs,
        "dsl_entry_mapped": dsl_entry_mapped,
        "dsl_exit_mapped": dsl_exit_mapped,
        "referenced_evidence_count": counts.referenced_evidence_count,
        "evidence_alignment_status": alignment_status,
        "lagging_entry_without_lead_evidence": lagging_entry_audit,
        "temporal_coherence_audit": temporal_coherence_audit,
        "ambiguous_regime_condition_audit": ambiguous_regime_condition_audit,
        "hard_fail_reasons": hard_fail_reasons,
    }
