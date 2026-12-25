"""交易计划节点及主张关联。"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from .audit import _normalize_claims, _normalized_trade_plan_nodes
from .fields import _as_dict, _as_list, _dedup_strings, _string


def _claim_direction_bucket(value: Any) -> Optional[str]:
    token = _string(value).lower()
    if not token:
        return None
    if any(word in token for word in ("up", "long", "bull", "buy", "rise", "rebound")):
        return "up"
    if any(word in token for word in ("down", "short", "bear", "sell", "fall", "drop")):
        return "down"
    return None


def _claim_type_bucket(claim: Mapping[str, Any]) -> str:
    return _string(claim.get("claim_type") or claim.get("type") or claim.get("phase")).lower()


def _trade_plan_phase_bucket(phase: Optional[str], node: Mapping[str, Any]) -> str:
    text = " ".join(
        [
            _string(phase),
            _string(node.get("phase")),
            _string(node.get("node_id")),
            _string(node.get("summary")),
            _string(node.get("exit_bias")),
            _string(node.get("entry_bias")),
            _string(node.get("condition")),
            _string(node.get("trigger")),
        ]
    ).lower()
    if any(token in text for token in ("exit", "risk", "stop", "invalid", "sell")):
        return "exit"
    return "entry"


def _select_claim_ids_for_trade_plan_node(
    *,
    phase: str,
    claims: list[dict[str, Any]],
    primary_entry_claim_id: str,
) -> list[str]:
    if not claims:
        return []
    if phase == "exit":
        for claim in claims:
            claim_type = _claim_type_bucket(claim)
            if claim_type in {"exit", "risk", "stop", "invalidation"}:
                return [str(claim["claim_id"])]
        for claim in claims:
            if _claim_direction_bucket(claim.get("expected_move")) == "down":
                return [str(claim["claim_id"])]
        return [primary_entry_claim_id] if primary_entry_claim_id else [str(claims[0]["claim_id"])]

    for claim in claims:
        claim_type = _claim_type_bucket(claim)
        if claim_type in {"entry", "signal", "thesis"}:
            return [str(claim["claim_id"])]
    for claim in claims:
        if _claim_direction_bucket(claim.get("expected_move")) == "up":
            return [str(claim["claim_id"])]
    return [primary_entry_claim_id] if primary_entry_claim_id else [str(claims[0]["claim_id"])]


def _claim_evidence_ids(claims_by_id: Mapping[str, Mapping[str, Any]], claim_ids: list[str]) -> list[str]:
    evidence_ids: list[str] = []
    for claim_id in claim_ids:
        evidence_ids.extend(
            _string(item)
            for item in _as_list(_as_dict(claims_by_id.get(claim_id)).get("evidence_ids"))
            if _string(item)
        )
    return _dedup_strings(evidence_ids)


def _trade_plan_claim_ids_replaceable(claim_ids: list[str], claim_id_set: set[str]) -> bool:
    if not claim_ids:
        return True
    placeholder_ids = {"claim_entry", "claim_exit"}
    return all(claim_id in placeholder_ids and claim_id not in claim_id_set for claim_id in claim_ids)


def _backfill_trade_plan_claim_links(
    trade_plan: Mapping[str, Any],
    prediction_contract: Mapping[str, Any],
    existing_claim_to_trade_plan_map: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    claims = _normalize_claims(prediction_contract)
    claim_id_set = {str(claim.get("claim_id")) for claim in claims if claim.get("claim_id")}
    claims_by_id = {str(claim["claim_id"]): claim for claim in claims if claim.get("claim_id")}
    payload = dict(trade_plan or {})
    changed = False
    if not claims:
        return payload, _as_dict(existing_claim_to_trade_plan_map), changed

    primary_entry_claim_id = ""
    for claim in claims:
        if _claim_type_bucket(claim) in {"entry", "signal", "thesis"}:
            primary_entry_claim_id = str(claim["claim_id"])
            break
    if not primary_entry_claim_id:
        for claim in claims:
            if _claim_direction_bucket(claim.get("expected_move")) == "up":
                primary_entry_claim_id = str(claim["claim_id"])
                break
    if not primary_entry_claim_id:
        primary_entry_claim_id = str(claims[0]["claim_id"])

    def _repair_node(node: Mapping[str, Any], *, phase: Optional[str] = None, index: int = 0) -> dict[str, Any]:
        nonlocal changed
        node_payload = _as_dict(node)
        if not node_payload:
            return {}
        phase_bucket = _trade_plan_phase_bucket(phase, node_payload)
        existing_node_id = _string(
            node_payload.get("node_id")
            or node_payload.get("plan_node_id")
            or node_payload.get("trade_plan_node_id")
            or node_payload.get("id")
        )
        fallback_node_id = (
            f"{phase_bucket}_step_1"
            if phase in {"entry", "exit"} and phase_bucket in {"entry", "exit"}
            else f"{phase_bucket}_{index}"
        )
        node_id = existing_node_id or fallback_node_id
        if node_payload.get("node_id") != node_id:
            node_payload["node_id"] = node_id
            changed = True
        if not _string(node_payload.get("phase")):
            node_payload["phase"] = phase_bucket
            changed = True
        claim_ids = _dedup_strings(_as_list(node_payload.get("claim_ids")))
        if _trade_plan_claim_ids_replaceable(claim_ids, claim_id_set):
            selected_claim_ids = _select_claim_ids_for_trade_plan_node(
                phase=phase_bucket,
                claims=claims,
                primary_entry_claim_id=primary_entry_claim_id,
            )
            if selected_claim_ids and claim_ids != selected_claim_ids:
                node_payload["claim_ids"] = selected_claim_ids
                claim_ids = selected_claim_ids
                changed = True
        evidence_ids = _dedup_strings(_as_list(node_payload.get("evidence_ids")))
        if not evidence_ids and claim_ids and all(claim_id in claim_id_set for claim_id in claim_ids):
            selected_evidence_ids = _claim_evidence_ids(claims_by_id, claim_ids)
            if selected_evidence_ids:
                node_payload["evidence_ids"] = selected_evidence_ids
                changed = True
        return node_payload

    if _as_dict(payload.get("entry")):
        payload["entry"] = _repair_node(_as_dict(payload.get("entry")), phase="entry")
    if _as_dict(payload.get("exit")):
        payload["exit"] = _repair_node(_as_dict(payload.get("exit")), phase="exit")

    for key, default_phase in (
        ("entries", "entry"),
        ("exits", "exit"),
        ("nodes", None),
        ("steps", None),
    ):
        if key not in payload:
            continue
        repaired_items = []
        for index, item in enumerate(_as_list(payload.get(key))):
            repaired = _repair_node(_as_dict(item), phase=default_phase, index=index)
            if repaired:
                repaired_items.append(repaired)
        if repaired_items != _as_list(payload.get(key)):
            payload[key] = repaired_items
            changed = True

    trade_step_to_claim_ids: dict[str, list[str]] = {}
    claim_to_trade_step_ids: dict[str, list[str]] = {claim_id: [] for claim_id in sorted(claim_id_set)}
    for node in _normalized_trade_plan_nodes(payload):
        node_id = _string(node.get("node_id"))
        if not node_id:
            continue
        node_claim_ids = _dedup_strings(_as_list(node.get("claim_ids")))
        if not node_claim_ids:
            continue
        trade_step_to_claim_ids[node_id] = node_claim_ids
        for claim_id in node_claim_ids:
            if claim_id in claim_to_trade_step_ids:
                claim_to_trade_step_ids[claim_id].append(node_id)

    claim_to_trade_plan_map = {
        **_as_dict(existing_claim_to_trade_plan_map),
        "claim_to_trade_step_ids": {
            claim_id: _dedup_strings(step_ids)
            for claim_id, step_ids in claim_to_trade_step_ids.items()
        },
        "trade_step_to_claim_ids": trade_step_to_claim_ids,
    }
    claim_to_trade_plan_map["mapped_claim_count"] = sum(
        1 for step_ids in claim_to_trade_plan_map["claim_to_trade_step_ids"].values() if step_ids
    )
    claim_to_trade_plan_map["trade_step_count"] = len(trade_step_to_claim_ids)
    claim_to_trade_plan_map["unmapped_claim_ids"] = [
        claim_id
        for claim_id, step_ids in claim_to_trade_plan_map["claim_to_trade_step_ids"].items()
        if not step_ids
    ]
    return payload, claim_to_trade_plan_map, changed
