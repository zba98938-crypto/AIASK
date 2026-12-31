"""Multi-source event signature + validation (sliced out)."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timezone
from typing import Any

from .event_constants import (
    SOURCE_TIER_A,
    SOURCE_TIER_B,
    SOURCE_TIER_C,
    _CONFLICT_CONFIDENCE_CAP,
    _MULTI_SOURCE_CONFIDENCE_CAP,
    _SINGLE_ANCHOR_CONFIDENCE_CAP,
    _TIER_DEFAULT_RELIABILITY,
    _coerce_date_text,
    _unique_list,
)
import logging

logger = logging.getLogger(__name__)

def _event_date_key(event: dict[str, Any]) -> str:
    for key in ("event_time", "publish_time", "evidence_time"):
        text = _coerce_date_text(event.get(key))
        if text:
            return text[:10]
    return "unknown_date"


_SIGNATURE_STOPWORDS = {
    "000001",
    "announcement",
    "announces",
    "company",
    "disclosure",
    "official",
    "says",
    "may",
    "from",
    "with",
    "about",
    "this",
    "that",
    "major",
}


def _title_keyword_signature(event: dict[str, Any]) -> str:
    event_type = str(event.get("event_type") or "").strip().lower()
    theme_codes = _unique_list(event.get("theme_codes"), limit=3)
    if event_type and event_type not in {"announcement", "market_news"}:
        return "-".join([event_type, *theme_codes]) if theme_codes else event_type

    text = " ".join(
        [
            str(event.get("event_name") or ""),
            str(event.get("summary") or ""),
            " ".join(str(item or "") for item in list(event.get("theme_codes") or [])),
        ]
    ).lower()
    text = re.sub(r"\b\d{6}\b", " ", text)
    tokens = [
        token
        for token in re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]{2,}", text)
        if len(token) >= 2 and token not in _SIGNATURE_STOPWORDS
    ]
    if not tokens:
        return str(event.get("event_type") or "event")
    return "-".join(sorted(dict.fromkeys(tokens))[:8])


def _event_signature(event: dict[str, Any]) -> str:
    entity_codes = ",".join(sorted(_unique_list(event.get("entity_codes"), limit=20))) or "unknown_entity"
    basis = "|".join(
        [
            entity_codes,
            str(event.get("event_type") or "event").strip().lower() or "event",
            _event_date_key(event),
            _title_keyword_signature(event),
        ]
    )
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:24]


def _event_signature_value(event: dict[str, Any]) -> str:
    metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
    summary = metadata.get("validation_summary") if isinstance(metadata.get("validation_summary"), dict) else {}
    signature = str(metadata.get("event_signature") or summary.get("event_signature") or "").strip()
    return signature or _event_signature(event)


def _validation_summary_value(event: dict[str, Any]) -> dict[str, Any]:
    metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
    summary = metadata.get("validation_summary") if isinstance(metadata.get("validation_summary"), dict) else {}
    return dict(summary or {})


def _direction_bucket(value: Any) -> str:
    token = str(value or "neutral").strip().lower()
    if token in {"up", "positive", "bullish", "long"}:
        return "up"
    if token in {"down", "negative", "bearish", "short"}:
        return "down"
    return "neutral"


def _source_provenance_records(event: dict[str, Any]) -> list[dict[str, Any]]:
    metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
    records = metadata.get("source_provenance_records")
    if isinstance(records, list):
        result = [dict(row) for row in records if isinstance(row, dict)]
        if result:
            return result
    provenance = metadata.get("source_provenance")
    if isinstance(provenance, dict):
        return [dict(provenance)]
    providers = _unique_list(event.get("provider_chain"), limit=30)
    uids = _unique_list(event.get("source_doc_uids"), limit=100)
    return [
        {"publisher_identity": providers[min(index, len(providers) - 1)] if providers else None,
         "source_doc_uid": uid}
        for index, uid in enumerate(uids)
    ]


def _dedupe_provenance_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in records:
        record = dict(raw or {})
        publisher = _publisher_identity(record.get("publisher_identity"))
        doc_uid = str(record.get("source_doc_uid") or "").strip()
        key = (publisher, doc_uid)
        if not publisher and not doc_uid:
            key = ("", hashlib.sha1(repr(sorted(record.items())).encode("utf-8")).hexdigest())
        if key not in merged:
            if publisher:
                record["publisher_identity"] = publisher
            merged[key] = record
            continue
        existing = merged[key]
        # Keep the earliest known retrieval as first-seen evidence. Retain
        # verification/update fields when they become available later.
        old_first = str(existing.get("first_retrieved_at") or "")
        new_first = str(record.get("first_retrieved_at") or "")
        if new_first and (not old_first or new_first < old_first):
            existing["first_retrieved_at"] = new_first
        for field in ("verified_at", "raw_response_sha256", "source_document_url", "request_parameters", "correction_of"):
            if record.get(field) not in (None, "", {}):
                existing[field] = record[field]
    return list(merged.values())


def _publisher_identity(value: Any) -> str:
    token = str(value or "").strip().lower()
    aliases = {
        "shanghai stock exchange": "sse",
        "sse.com.cn": "sse",
        "cn info": "cninfo",
        "cninfo.com.cn": "cninfo",
    }
    return aliases.get(token, token)


def _source_relationships(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for event in rows:
        docs = _unique_list(event.get("source_doc_uids"), limit=100)
        fallback_doc = docs[0] if docs else str(event.get("event_id") or "")
        for provenance in _source_provenance_records(event):
            publisher = _publisher_identity(provenance.get("publisher_identity"))
            doc_uid = str(provenance.get("source_doc_uid") or fallback_doc)
            if publisher or doc_uid:
                records.append({
                    "publisher_identity": publisher or None,
                    "source_doc_uid": doc_uid or None,
                    "correction_of": provenance.get("correction_of"),
                    "direction": _direction_bucket(event.get("direction")),
                })
    unique_records: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for record in records:
        key = (str(record.get("publisher_identity") or ""), str(record.get("source_doc_uid") or ""), str(record.get("correction_of") or ""))
        if key not in seen:
            seen.add(key)
            unique_records.append(record)

    relationships: list[dict[str, Any]] = []
    for record in unique_records:
        related = record.get("correction_of")
        if related:
            relationships.append({
                "kind": "same_publisher_correction",
                "publisher_identity": record.get("publisher_identity"),
                "source_doc_uid": record.get("source_doc_uid"),
                "related_doc_uid": related,
            })
    correction_pairs = {
        (str(record.get("publisher_identity") or ""), str(record.get("source_doc_uid") or ""), str(record.get("correction_of") or ""))
        for record in unique_records if record.get("correction_of")
    }
    by_publisher: dict[str, list[str]] = {}
    for record in unique_records:
        publisher = str(record.get("publisher_identity") or "")
        doc_uid = str(record.get("source_doc_uid") or "")
        if publisher and doc_uid:
            by_publisher.setdefault(publisher, []).append(doc_uid)
    for publisher, doc_uids in by_publisher.items():
        docs = list(dict.fromkeys(doc_uids))
        if len(docs) > 1:
            relationships.append({
                "kind": "same_publisher_repost",
                "publisher_identity": publisher,
                "source_doc_uids": docs,
            })
    for publisher, doc_uids in by_publisher.items():
        by_doc: dict[str, str] = {}
        for record in unique_records:
            if record.get("publisher_identity") == publisher and record.get("source_doc_uid"):
                by_doc[str(record["source_doc_uid"])] = str(record.get("direction") or "neutral")
        docs = list(by_doc)
        for left_index, left_doc in enumerate(docs):
            for right_doc in docs[left_index + 1:]:
                if {by_doc[left_doc], by_doc[right_doc]} != {"up", "down"}:
                    continue
                if (publisher, left_doc, right_doc) in correction_pairs or (publisher, right_doc, left_doc) in correction_pairs:
                    continue
                relationships.append({
                    "kind": "same_publisher_direction_conflict",
                    "publisher_identity": publisher,
                    "left_doc_uid": left_doc,
                    "right_doc_uid": right_doc,
                    "left_direction": by_doc[left_doc],
                    "right_direction": by_doc[right_doc],
                })
    for left_index, left in enumerate(unique_records):
        for right in unique_records[left_index + 1:]:
            left_publisher = str(left.get("publisher_identity") or "")
            right_publisher = str(right.get("publisher_identity") or "")
            if not left_publisher or not right_publisher or left_publisher == right_publisher:
                continue
            if {str(left.get("direction")), str(right.get("direction"))} == {"up", "down"}:
                relationships.append({
                    "kind": "independent_source_direction_conflict",
                    "left_publisher_identity": left_publisher,
                    "right_publisher_identity": right_publisher,
                    "left_doc_uid": left.get("source_doc_uid"),
                    "right_doc_uid": right.get("source_doc_uid"),
                    "left_direction": left.get("direction"),
                    "right_direction": right.get("direction"),
                })
    return relationships


class MultiSourceEventValidator:
    """Validate occurrence and alpha confirmation without requiring new tables."""

    def validate(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for raw in [dict(item or {}) for item in list(events or []) if isinstance(item, dict)]:
            signature = _event_signature_value(raw)
            raw.setdefault("metadata", {})
            if isinstance(raw["metadata"], dict):
                raw["metadata"]["event_signature"] = signature
            grouped.setdefault(signature, []).append(raw)
        return [self._merge(signature, rows) for signature, rows in grouped.items()]

    def _merge(self, signature: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
        primary = self._select_primary(rows)
        source_doc_uids = _unique_list([item.get("source_doc_uids") for item in rows], limit=100)
        provider_chain = _unique_list([item.get("provider_chain") for item in rows], limit=30)
        source_types = _unique_list([item.get("source_types") for item in rows], limit=30)
        entity_codes = _unique_list([item.get("entity_codes") for item in rows], limit=30)
        theme_codes = _unique_list([item.get("theme_codes") for item in rows], limit=20)
        official_anchor_count = max(
            self._summary_count(rows, "official_anchor_count"),
            self._summary_count(rows, "official_anchor_count") + self._new_raw_source_count(rows, SOURCE_TIER_A),
        )
        institutional_anchor_count = max(
            self._summary_count(rows, "institutional_anchor_count"),
            self._summary_count(rows, "institutional_anchor_count") + self._new_raw_source_count(rows, SOURCE_TIER_B),
        )
        media_confirm_count = max(
            self._summary_count(rows, "media_confirm_count"),
            self._summary_count(rows, "media_confirm_count") + self._new_raw_source_count(rows, SOURCE_TIER_C),
        )
        provenance_records = _dedupe_provenance_records(
            [record for item in rows for record in _source_provenance_records(item)]
        )
        independent_publishers = {
            _publisher_identity(record.get("publisher_identity"))
            for record in provenance_records
            if _publisher_identity(record.get("publisher_identity"))
        }
        if not independent_publishers:
            independent_publishers = {_publisher_identity(provider) for provider in provider_chain if _publisher_identity(provider)}
        cross_source_count = max(
            len(independent_publishers),
            *(max(1, int(item.get("cross_source_count") or _validation_summary_value(item).get("cross_source_count") or 1)) for item in rows),
            1,
        )
        source_relationships = _source_relationships(rows)
        conflict_publishers = {
            publisher for relationship in source_relationships
            if relationship.get("kind") == "independent_source_direction_conflict"
            for publisher in (relationship.get("left_publisher_identity"), relationship.get("right_publisher_identity"))
        }
        directions = {
            _direction_bucket(item.get("direction")) for item in rows
            if not independent_publishers or any(
                _publisher_identity(record.get("publisher_identity")) in conflict_publishers
                for record in _source_provenance_records(item)
            )
        }
        conflict_count = max(
            1 if {"up", "down"}.issubset(directions) or any(
                relationship.get("kind") in {"independent_source_direction_conflict", "same_publisher_direction_conflict"}
                for relationship in source_relationships
            ) else 0,
            *(int(_validation_summary_value(item).get("conflict_count") or 0) for item in rows),
        )
        has_verified_anchor = official_anchor_count + institutional_anchor_count > 0
        has_invalid_core = any(str(item.get("status") or "").strip().lower() in {"rejected", "degraded"} for item in rows)

        if not entity_codes:
            occurrence_status = "rejected"
            alpha_status = "missing_entity_codes"
            status = "rejected"
            reject_reason = "missing_entity_codes"
            confidence_cap_reason = "missing_entity_codes"
        elif has_invalid_core and not has_verified_anchor:
            occurrence_status = str(primary.get("status") or "degraded")
            alpha_status = "source_degraded"
            status = str(primary.get("status") or "degraded")
            reject_reason = str(primary.get("reject_reason") or "source_degraded")
            confidence_cap_reason = reject_reason
        elif not has_verified_anchor:
            occurrence_status = "provisional"
            alpha_status = "news_only_rejected"
            status = "provisional"
            reject_reason = "news_only_or_low_tier_source"
            confidence_cap_reason = "news_only_requires_official_or_institutional_anchor"
        elif conflict_count:
            occurrence_status = "verified_conflicted"
            alpha_status = "conflicted"
            status = "verified"
            reject_reason = "direction_conflict"
            confidence_cap_reason = "direction_conflict"
        elif cross_source_count <= 1 and official_anchor_count + institutional_anchor_count == 1:
            occurrence_status = "verified_single_anchor"
            alpha_status = "single_anchor_unconfirmed"
            status = "verified"
            reject_reason = None
            confidence_cap_reason = "single_official_or_institutional_anchor"
        else:
            occurrence_status = "verified_multi_source"
            alpha_status = "confirmed"
            status = "verified"
            reject_reason = None
            confidence_cap_reason = None

        if conflict_count:
            direction = "neutral"
        else:
            direction = _direction_bucket(primary.get("direction"))

        if official_anchor_count:
            source_tier = SOURCE_TIER_A
        elif institutional_anchor_count:
            source_tier = SOURCE_TIER_B
        else:
            source_tier = SOURCE_TIER_C

        reliability = self._validated_reliability(
            rows,
            alpha_status=alpha_status,
            cross_source_count=cross_source_count,
        )
        event_id = f"mevt_{hashlib.sha1(signature.encode('utf-8')).hexdigest()[:24]}"
        checksum_basis = "|".join([signature, ",".join(source_doc_uids), ",".join(provider_chain)])
        validation_summary = {
            "event_signature": signature,
            "official_anchor_count": official_anchor_count,
            "institutional_anchor_count": institutional_anchor_count,
            "media_confirm_count": media_confirm_count,
            "cross_source_count": cross_source_count,
            "conflict_count": conflict_count,
            "provider_chain": list(provider_chain),
            "source_doc_uids": list(source_doc_uids),
            "independent_publisher_count": len(independent_publishers),
            "source_relationships": source_relationships,
            "occurrence_status": occurrence_status,
            "alpha_confirmation_status": alpha_status,
            "confidence_cap_reason": confidence_cap_reason,
        }
        metadata = dict(primary.get("metadata") or {})
        metadata.update(
            {
                "validation_summary": validation_summary,
                "event_signature": signature,
                "occurrence_status": occurrence_status,
                "alpha_confirmation_status": alpha_status,
                "confidence_cap_reason": confidence_cap_reason,
                "diagnostic_only": status != "verified" or alpha_status in {"news_only_rejected", "conflicted"},
                "source_provenance_records": provenance_records,
                "source_relationships": source_relationships,
            }
        )
        merged = dict(primary)
        merged.update(
            {
                "event_id": event_id,
                "event_anchor_id": event_id,
                "entity_codes": entity_codes,
                "theme_codes": theme_codes or list(primary.get("theme_codes") or []),
                "direction": direction,
                "source_doc_uids": source_doc_uids,
                "source_tier": source_tier,
                "source_types": source_types,
                "provider_chain": provider_chain,
                "reliability_score": reliability,
                "cross_source_count": cross_source_count,
                "status": status,
                "reject_reason": reject_reason,
                "checksum": hashlib.sha1(checksum_basis.encode("utf-8")).hexdigest(),
                "metadata": metadata,
            }
        )
        return merged

    @staticmethod
    def _summary_count(rows: list[dict[str, Any]], key: str) -> int:
        count = 0
        for item in rows:
            try:
                count = max(count, int(_validation_summary_value(item).get(key) or 0))
            except (TypeError, ValueError) as _swallowed:
                logger.warning("packages/akshare-mcp/src/akshare_mcp/services/event_validation.py:262: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                continue
        return count

    @staticmethod
    def _new_raw_source_count(rows: list[dict[str, Any]], source_tier: str) -> int:
        existing_publishers = {
            _publisher_identity(record.get("publisher_identity"))
            for item in rows if _validation_summary_value(item)
            for record in _source_provenance_records(item)
            if _publisher_identity(record.get("publisher_identity"))
        }
        seen: set[str] = set()
        for item in rows:
            if _validation_summary_value(item):
                continue
            if str(item.get("source_tier") or "").lower() != source_tier:
                continue
            publishers = {
                _publisher_identity(record.get("publisher_identity"))
                for record in _source_provenance_records(item)
                if _publisher_identity(record.get("publisher_identity"))
            }
            if not publishers:
                publishers = {_publisher_identity(provider) for provider in _unique_list(item.get("provider_chain"), limit=30)}
            for publisher in publishers:
                if publisher and publisher not in existing_publishers:
                    seen.add(publisher)
        return len(seen)

    @staticmethod
    def _select_primary(rows: list[dict[str, Any]]) -> dict[str, Any]:
        tier_rank = {SOURCE_TIER_A: 3, SOURCE_TIER_B: 2, SOURCE_TIER_C: 1}
        return max(
            rows,
            key=lambda item: (
                tier_rank.get(str(item.get("source_tier") or "").lower(), 0),
                float(item.get("reliability_score") or 0.0),
                len(list(item.get("source_doc_uids") or [])),
            ),
        )

    @staticmethod
    def _validated_reliability(
        rows: list[dict[str, Any]],
        *,
        alpha_status: str,
        cross_source_count: int,
    ) -> float:
        max_score = max(float(item.get("reliability_score") or 0.0) for item in rows) if rows else 0.0
        if alpha_status == "single_anchor_unconfirmed":
            return round(min(max_score, _SINGLE_ANCHOR_CONFIDENCE_CAP), 4)
        if alpha_status == "confirmed":
            if any(str(item.get("source_tier") or "").lower() == SOURCE_TIER_A for item in rows):
                max_score = max(max_score, _TIER_DEFAULT_RELIABILITY[SOURCE_TIER_A])
            elif any(str(item.get("source_tier") or "").lower() == SOURCE_TIER_B for item in rows):
                max_score = max(max_score, _TIER_DEFAULT_RELIABILITY[SOURCE_TIER_B])
            uplifted = max_score + min(0.06, 0.025 * max(0, int(cross_source_count or 1) - 1))
            return round(min(uplifted, _MULTI_SOURCE_CONFIDENCE_CAP), 4)
        if alpha_status == "conflicted":
            return round(min(max_score, _CONFLICT_CONFIDENCE_CAP), 4)
        return round(min(max_score, 0.49), 4)
