"""Verify and rank event anchors before building candidate evidence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional

from ..targets import _normalize_target_codes
from .candidates import CandidateFields


@dataclass(slots=True)
class VerifiedTheme:
    anchor_id: str
    source_tier: str
    source_doc_uids: list[str]
    validation_summary: dict
    conflict_count: int


class EventAnchors(CandidateFields):
    @classmethod
    def _verified_theme(cls, event: dict, theme: dict, event_id: str | None) -> VerifiedTheme | None:
        source = str(theme.get("source") or event.get("source") or "").strip().lower()
        source_tier = str(theme.get("source_tier") or event.get("source_tier") or "").strip().lower()
        source_doc_uids = cls._normalize_text_list(
            theme.get("source_doc_uids") or event.get("source_doc_uids"),
            limit=8,
        )
        event_anchor_id = str(theme.get("event_anchor_id") or event.get("event_anchor_id") or event_id or "").strip()
        validation_summary = dict(theme.get("validation_summary") or event.get("validation_summary") or {})
        alpha_status = (
            str(
                theme.get("alpha_confirmation_status")
                or event.get("alpha_confirmation_status")
                or validation_summary.get("alpha_confirmation_status")
                or ""
            )
            .strip()
            .lower()
        )
        occurrence_status = (
            str(
                theme.get("occurrence_status")
                or event.get("occurrence_status")
                or validation_summary.get("occurrence_status")
                or ""
            )
            .strip()
            .lower()
        )
        conflict_count = int(
            theme.get("conflict_count") or event.get("conflict_count") or validation_summary.get("conflict_count") or 0
        )
        if not (
            bool(theme.get("verified_event_anchor") or event.get("verified_event_anchor"))
            and source == "market_events_normalized"
            and source_tier in {"tier_a", "tier_b"}
            and source_doc_uids
            and event_anchor_id
            and (not occurrence_status or occurrence_status.startswith("verified"))
            and alpha_status not in {"news_only_rejected", "source_degraded", "conflicted"}
            and conflict_count <= 0
        ):
            return None
        return VerifiedTheme(event_anchor_id, source_tier, source_doc_uids, validation_summary, conflict_count)

    @classmethod
    def _build_event_prefilter(
        cls,
        *,
        observed_sources: Optional[List[str]] = None,
        evidence_summary: str = "",
        event_id: str = "",
        theme_code: str = "",
        focus_industries: Optional[List[str]] = None,
        event_anchor: Optional[dict[str, Any]] = None,
        confirmation_count: Optional[int] = None,
        anchor_strength: Any = None,
        required: bool = True,
        profile: str = "announcement_flow_sector_v1",
        min_confirmations: int = 1,
    ) -> dict:
        allowed_sources = ["market_events_normalized"]
        normalized_sources = [
            token for token in cls._normalize_text_list(observed_sources, limit=6) if token in allowed_sources
        ]
        normalized_focus = cls._normalize_text_list(focus_industries, limit=3)
        min_conf = max(1, int(min_confirmations or 1))
        normalized_event_anchor = dict(event_anchor or {})
        normalized_event_anchor = {
            "source": str(normalized_event_anchor.get("source") or "").strip() or None,
            "id": str(normalized_event_anchor.get("id") or "").strip() or None,
            "type": str(normalized_event_anchor.get("type") or "").strip() or None,
            "strength": normalized_event_anchor.get("strength"),
            "theme_code": str(normalized_event_anchor.get("theme_code") or "").strip() or None,
            "focus_industries": cls._normalize_text_list(
                normalized_event_anchor.get("focus_industries"),
                normalized_focus,
                limit=3,
            ),
            "target_symbols": _normalize_target_codes(normalized_event_anchor.get("target_symbols"), limit=6),
            "source_doc_uids": cls._normalize_text_list(
                normalized_event_anchor.get("source_doc_uids"),
                limit=8,
            ),
            "source_tier": str(normalized_event_anchor.get("source_tier") or "").strip() or None,
            "reliability_score": normalized_event_anchor.get("reliability_score"),
            "evidence_time": str(normalized_event_anchor.get("evidence_time") or "").strip() or None,
            "provider_chain": cls._normalize_text_list(
                normalized_event_anchor.get("provider_chain"),
                limit=6,
            ),
            "verified_event_anchor": bool(normalized_event_anchor.get("verified_event_anchor")),
            "validation_summary": dict(normalized_event_anchor.get("validation_summary") or {}),
            "occurrence_status": str(normalized_event_anchor.get("occurrence_status") or "").strip() or None,
            "alpha_confirmation_status": str(normalized_event_anchor.get("alpha_confirmation_status") or "").strip()
            or None,
            "confidence_cap_reason": str(normalized_event_anchor.get("confidence_cap_reason") or "").strip() or None,
            "needs_alpha_confirmation": bool(normalized_event_anchor.get("needs_alpha_confirmation")),
            "conflict_count": int(normalized_event_anchor.get("conflict_count") or 0),
        }
        if not any(
            normalized_event_anchor.get(key) not in (None, "", [], {})
            for key in ("source", "id", "type", "theme_code", "target_symbols")
        ):
            normalized_event_anchor = {}
        effective_confirmation_count = (
            max(0, int(confirmation_count)) if confirmation_count is not None else len(normalized_sources)
        )
        effective_anchor_strength = (
            anchor_strength if anchor_strength not in (None, "", [], {}) else normalized_event_anchor.get("strength")
        )
        passed = (not required) or (
            cls._event_anchor_has_explicit_source(normalized_event_anchor) and effective_confirmation_count >= min_conf
        )
        status = "passed" if passed else ("missing" if not normalized_sources else "insufficient_confirmations")
        return {
            "required": bool(required),
            "profile": str(profile or "announcement_flow_sector_v1").strip() or "announcement_flow_sector_v1",
            "allowed_sources": list(allowed_sources),
            "observed_sources": normalized_sources,
            "observed_confirmation_count": len(normalized_sources),
            "confirmation_count": effective_confirmation_count,
            "min_confirmations": min_conf,
            "passed": passed,
            "status": status,
            "event_id": str(event_id or "").strip() or None,
            "theme_code": str(theme_code or "").strip() or None,
            "focus_industries": normalized_focus,
            "evidence_summary": str(evidence_summary or "").strip() or None,
            "event_anchor": dict(normalized_event_anchor),
            "anchor_strength": effective_anchor_strength,
        }

    @classmethod
    def _snapshot_event_anchor(
        cls,
        snapshot: Optional[dict],
        *,
        source: str = "",
        trigger_signal: Optional[dict] = None,
    ) -> dict:
        payload = dict(snapshot or {})
        source_name = str(source or payload.get("source") or "").strip().lower()
        trigger_field = str((trigger_signal or {}).get("field") or payload.get("trigger_field") or "").strip().lower()
        event_id = str(payload.get("event_id") or "").strip()
        announcement_id = str(payload.get("announcement_id") or "").strip()
        announcement_ids = cls._normalize_text_list(payload.get("announcement_ids"), limit=4)
        event_type = str(payload.get("event_type") or payload.get("catalyst_type") or "").strip().lower()
        theme_code = str(payload.get("theme_code") or "").strip()
        hot_sectors = cls._normalize_text_list(payload.get("hot_sectors"), limit=3)
        if (
            event_id
            or announcement_id
            or announcement_ids
            or event_type in {"announcement", "earnings", "filing", "news"}
            or source_name == "announcement"
        ):
            anchor_id = (
                event_id
                or announcement_id
                or (announcement_ids[0] if announcement_ids else "")
                or event_type
                or "announcement"
            )
            return {
                "source": "announcement",
                "id": anchor_id,
                "type": event_type or "announcement",
                "strength": cls._safe_float(payload.get("confidence") or payload.get("intensity") or 1.0),
                "theme_code": theme_code or None,
                "focus_industries": list(hot_sectors),
                "target_symbols": _normalize_target_codes(payload.get("target_symbols"), limit=6),
            }
        if source_name == "fund_flow" or trigger_field in {"north_fund_3d_net", "margin_5d_change_pct"}:
            return {
                "source": "fund_flow",
                "id": trigger_field or source_name or "fund_flow",
                "type": "fund_flow",
                "strength": cls._safe_float((trigger_signal or {}).get("value") or payload.get(trigger_field) or 0.0),
                "focus_industries": list(hot_sectors),
                "target_symbols": _normalize_target_codes(payload.get("target_symbols"), limit=6),
            }

        event_driven = dict(payload.get("event_driven") or {})
        event_items = [dict(item or {}) for item in list(event_driven.get("events") or []) if isinstance(item, dict)]
        preferred_focus = set(hot_sectors)
        ranked_events: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
        for event in event_items:
            themes = [dict(item or {}) for item in list(event.get("themes") or []) if isinstance(item, dict)]
            for theme in themes:
                if cls._verified_theme(event, theme, event.get("event_id")) is None:
                    continue
                focus_name = str(theme.get("theme_name") or theme.get("theme_code") or "").strip()
                target_symbols = _normalize_target_codes(theme.get("target_symbols"), limit=6)
                score_summary = dict(theme.get("score_summary") or {})
                avg_score = cls._safe_float(score_summary.get("avg_final_score") or 0.0)
                confidence = cls._safe_float(event.get("confidence") or event.get("intensity") or 0.0)
                focus_bonus = 1.0 if (focus_name and focus_name in preferred_focus) else 0.0
                target_bonus = 0.5 if target_symbols else 0.0
                ranked_events.append((avg_score + confidence + focus_bonus + target_bonus, event, theme))
        if ranked_events:
            ranked_events.sort(key=lambda item: item[0], reverse=True)
            _score, event, theme = ranked_events[0]
            focus_name = str(theme.get("theme_name") or theme.get("theme_code") or "").strip()
            return {
                "source": "market_events_normalized",
                "id": str(
                    theme.get("event_anchor_id") or event.get("event_anchor_id") or event.get("event_id") or ""
                ).strip()
                or None,
                "type": str(event.get("event_type") or "sector_catalyst").strip() or "sector_catalyst",
                "strength": round(
                    max(
                        cls._safe_float((theme.get("score_summary") or {}).get("avg_final_score") or 0.0),
                        cls._safe_float(event.get("confidence") or event.get("intensity") or 0.0),
                    ),
                    4,
                ),
                "theme_code": str(theme.get("theme_code") or "").strip() or None,
                "focus_industries": cls._normalize_text_list(focus_name, hot_sectors, limit=3),
                "target_symbols": _normalize_target_codes(theme.get("target_symbols"), limit=6),
                "source_doc_uids": cls._normalize_text_list(
                    theme.get("source_doc_uids") or event.get("source_doc_uids"),
                    limit=8,
                ),
                "source_tier": str(theme.get("source_tier") or event.get("source_tier") or "").strip() or None,
                "reliability_score": theme.get("reliability_score") or event.get("reliability_score"),
                "evidence_time": theme.get("evidence_time") or event.get("evidence_time"),
                "provider_chain": cls._normalize_text_list(
                    theme.get("provider_chain") or event.get("provider_chain"),
                    limit=6,
                ),
                "verified_event_anchor": True,
                "validation_summary": dict(theme.get("validation_summary") or event.get("validation_summary") or {}),
                "occurrence_status": theme.get("occurrence_status") or event.get("occurrence_status"),
                "alpha_confirmation_status": theme.get("alpha_confirmation_status")
                or event.get("alpha_confirmation_status"),
                "confidence_cap_reason": theme.get("confidence_cap_reason") or event.get("confidence_cap_reason"),
                "needs_alpha_confirmation": bool(
                    theme.get("needs_alpha_confirmation") or event.get("needs_alpha_confirmation")
                ),
                "conflict_count": int(theme.get("conflict_count") or event.get("conflict_count") or 0),
            }
        return {}

    @classmethod
    def _snapshot_event_prefilter(
        cls,
        snapshot: Optional[dict],
        *,
        source: str = "",
        trigger_signal: Optional[dict] = None,
    ) -> dict:
        payload = dict(snapshot or {})
        observed_sources: List[str] = []
        evidence_parts: List[str] = []
        theme_code = str(payload.get("theme_code") or "").strip()
        hot_sectors = cls._normalize_text_list(payload.get("hot_sectors"), limit=3)
        source_name = str(source or payload.get("source") or "").strip().lower()
        trigger_field = str((trigger_signal or payload.get("trigger_signal") or {}).get("field") or "").strip().lower()
        event_anchor = cls._snapshot_event_anchor(payload, source=source_name, trigger_signal=trigger_signal)
        anchor_source = str(event_anchor.get("source") or "").strip().lower()
        if anchor_source == "announcement":
            observed_sources.append("announcement")
            evidence_parts.append(
                f"announcement:{event_anchor.get('id') or event_anchor.get('type') or 'announcement'}"
            )
        if anchor_source == "market_events_normalized":
            observed_sources.append("market_events_normalized")
            sector_focus = cls._normalize_text_list(event_anchor.get("focus_industries"), hot_sectors, limit=2)
            evidence_parts.append(
                f"market_events_normalized:{event_anchor.get('id') or event_anchor.get('theme_code') or ','.join(sector_focus) or 'event'}"
            )
        if source_name == "fund_flow" or trigger_field in {"north_fund_3d_net", "margin_5d_change_pct"}:
            observed_sources.append("fund_flow")
            evidence_parts.append(f"fund_flow:{trigger_field or source_name}")
        return cls._build_event_prefilter(
            observed_sources=observed_sources,
            evidence_summary=" | ".join(part for part in evidence_parts if part),
            event_id=str(event_anchor.get("id") or payload.get("event_id") or "").strip(),
            theme_code=theme_code,
            focus_industries=cls._normalize_text_list(event_anchor.get("focus_industries"), hot_sectors, limit=3),
            event_anchor=event_anchor,
            confirmation_count=len(observed_sources),
            anchor_strength=event_anchor.get("strength"),
            required=True,
        )

    @staticmethod
    def _event_anchor_has_explicit_source(event_anchor: Optional[dict[str, Any]]) -> bool:
        payload = dict(event_anchor or {})
        source = str(payload.get("source") or "").strip().lower()
        if source == "market_events_normalized":
            source_tier = str(payload.get("source_tier") or "").strip().lower()
            source_doc_uids = [
                str(item or "").strip()
                for item in list(payload.get("source_doc_uids") or [])
                if str(item or "").strip()
            ]
            return bool(
                payload.get("verified_event_anchor")
                and source_tier in {"tier_a", "tier_b"}
                and source_doc_uids
                and str(payload.get("id") or "").strip()
                and str(payload.get("alpha_confirmation_status") or "").strip().lower()
                not in {"news_only_rejected", "source_degraded", "conflicted"}
                and int(payload.get("conflict_count") or 0) <= 0
            )
        return False
