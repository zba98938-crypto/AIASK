"""Shared checks for normalized events, cluster evidence and task anchors."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

_SHANGHAI = timezone(timedelta(hours=8))


def event_tokens(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    return list(dict.fromkeys(
        value.strip() for value in values if isinstance(value, str) and value.strip()
    ))


def event_revision(event: dict) -> str:
    """Bind signal evidence to a material revision, independent of polling times."""
    data = {key: event.get(key) for key in (
        "event_id", "event_anchor_id", "event_type", "event_name", "summary", "status",
        "source_tier", "source_doc_uids", "provider_chain", "source_types", "direction",
        "reliability_score", "entity_codes", "theme_codes", "checksum", "cross_source_count",
        "event_time", "publish_time", "evidence_time", "freshness_status", "metadata", "reject_reason",
    )}
    text = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def evidence_problem(*layers: dict) -> str | None:
    """A veto in any layer wins over a more optimistic nested or parent value."""
    records = []
    for layer in layers:
        if not isinstance(layer, dict):
            return "invalid_validation_summary"
        records.append(layer)
        for key in ("validation_summary", "event_validation_summary"):
            if layer.get(key) is not None:
                if not isinstance(layer[key], dict):
                    return "invalid_validation_summary"
                records.append(layer[key])
    for row in records:
        try:
            conflicts = int(row.get("conflict_count") or 0)
        except (TypeError, ValueError, OverflowError):
            return "invalid_validation_summary"
        if conflicts < 0:
            return "invalid_validation_summary"
        if (conflicts or str(row.get("occurrence_status") or "").lower() == "verified_conflicted"
                or str(row.get("alpha_confirmation_status") or "").lower() == "conflicted"
                or row.get("reject_reason") == "direction_conflict"):
            return "direction_conflict"
    for row in records:
        if row.get("diagnostic_reason") and row.get("diagnostic_only"):
            return str(row["diagnostic_reason"])
    for row in records:
        freshness = str(row.get("freshness_status") or "").strip().lower()
        if freshness in {"stale", "expired", "outdated"}:
            return "stale_event"
        if freshness in {"post_hoc_rejected", "future", "invalid"}:
            return "post_hoc_rejected"
        if row.get("diagnostic_only") or row.get("status") == "diagnostic":
            return row.get("diagnostic_reason") or "diagnostic_only"
        if row.get("normalized_event_status") not in {None, "", "verified"}:
            return str(row["normalized_event_status"])
        if row.get("verified_event_anchor") is not None and row["verified_event_anchor"] is not True:
            return "unverified_event_anchor"
        occurrence = str(row.get("occurrence_status") or "").strip().lower()
        if occurrence and occurrence not in {"verified", "verified_single_anchor", "verified_multi_source"}:
            return "unverified_occurrence"
        alpha = str(row.get("alpha_confirmation_status") or "").strip().lower()
        if alpha and alpha not in {"confirmed", "single_anchor_unconfirmed"}:
            return alpha if alpha in {"news_only_rejected", "source_degraded"} else "invalid_alpha_status"
    return None


def evidence_time_problem(value: Any, *, as_of: Any = None, lookback_days: int | None = None, defer_cutoff: bool = False) -> str | None:
    if not str(value or "").strip():
        return "missing_evidence_time"
    try:
        instant = datetime.fromisoformat(str(value))
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=_SHANGHAI)
        instant = instant.astimezone(_SHANGHAI)
        if as_of is None and defer_cutoff:
            return None
        cutoff = datetime.now(_SHANGHAI) if as_of is None else datetime.fromisoformat(str(as_of))
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=_SHANGHAI)
        cutoff = cutoff.astimezone(_SHANGHAI)
        if as_of is not None and len(str(as_of)) == 10:
            cutoff = cutoff.replace(hour=23, minute=59, second=59, microsecond=999999)
        day = cutoff.date()
    except (TypeError, ValueError, OverflowError):
        return "invalid_evidence_time"
    if instant > cutoff:
        return "post_hoc_rejected"
    if lookback_days is not None and (day - instant.date()).days > lookback_days:
        return "stale_event"
    return None


def task_anchor(event: dict, theme: dict, *, as_of=None) -> dict:
    """The theme can add detail but cannot clear a conflicting parent verdict."""
    evidence = event.get("evidence") if isinstance(event.get("evidence"), dict) else {}
    if not event.get("event_id") or evidence_problem(event, evidence, theme):
        return {"verified": False}
    combined = {**evidence, **event, **theme}
    docs = event_tokens(combined.get("source_doc_uids"))
    anchor = str(combined.get("event_anchor_id") or event.get("event_id") or "").strip()
    tier = str(combined.get("source_tier") or "").lower()
    for layer in (event, evidence, theme):
        if any(evidence_time_problem(layer[key], as_of=as_of)
               for key in ("evidence_time", "available_at", "acquired_at") if layer.get(key)):
            return {"verified": False}
        if "source_doc_uids" in layer and set(event_tokens(layer["source_doc_uids"])) != set(docs):
            return {"verified": False}
        if layer.get("event_anchor_id") and layer["event_anchor_id"] != anchor:
            return {"verified": False}
        if layer.get("source_tier") and layer["source_tier"] != tier:
            return {"verified": False}
    summary = dict(combined.get("validation_summary") or {})
    alpha = combined.get("alpha_confirmation_status") or summary.get("alpha_confirmation_status")
    return {
        "verified": bool(
            combined.get("verified_event_anchor") is True and anchor and docs
            and tier in {"tier_a", "tier_b"} and combined.get("source") == "market_events_normalized"
        ),
        "event_anchor_id": anchor, "source_doc_uids": docs, "source_tier": tier,
        "provider_chain": event_tokens(combined.get("provider_chain")),
        "reliability_score": combined.get("reliability_score"), "evidence_time": combined.get("evidence_time"),
        "normalized_revision": combined.get("normalized_revision"),
        "validation_summary": summary,
        "occurrence_status": combined.get("occurrence_status") or summary.get("occurrence_status"),
        "alpha_confirmation_status": alpha,
        "confidence_cap_reason": combined.get("confidence_cap_reason") or summary.get("confidence_cap_reason"),
        "needs_alpha_confirmation": bool(event.get("needs_alpha_confirmation")
                                         or combined.get("needs_alpha_confirmation")
                                         or alpha == "single_anchor_unconfirmed"),
        "conflict_count": 0,
    }


def event_task_id(event_id: str, theme_code: str) -> str:
    return f"event_{event_id}_{theme_code}"
