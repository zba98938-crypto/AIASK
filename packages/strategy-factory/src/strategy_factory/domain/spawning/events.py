"""Create breakout candidates from verified, explicitly targeted market events."""

from __future__ import annotations

from typing import List

from ..targets import _normalize_target_codes
from .anchors import EventAnchors


class EventSignals(EventAnchors):
    def _from_event_driven(self, snapshot: dict) -> List[dict]:
        out: List[dict] = []
        event_driven = dict(snapshot.get("event_driven") or {})
        events = [dict(item or {}) for item in list(event_driven.get("events") or []) if isinstance(item, dict)]
        for event in events[:4]:
            event_id = str(event.get("event_id") or "").strip()
            event_type = str(event.get("event_type") or "event").strip().lower() or "event"
            event_name = str(event.get("event_name") or event.get("summary") or event_id or "event").strip()
            themes = [dict(item or {}) for item in list(event.get("themes") or []) if isinstance(item, dict)]
            for theme in themes[:3]:
                verified = self._verified_theme(event, theme, event_id)
                if verified is None:
                    continue
                strategy_preferences = {
                    str(item or "").strip()
                    for item in list(theme.get("preferred_strategy_types") or theme.get("strategy_preferences") or [])
                    if str(item or "").strip()
                }
                if strategy_preferences and "event_structure_breakout" not in strategy_preferences:
                    continue
                target_symbols = _normalize_target_codes(theme.get("target_symbols"), limit=3)
                if not target_symbols:
                    continue
                focus_name = str(theme.get("theme_name") or theme.get("theme_code") or event_name).strip()
                event_anchor = {
                    "source": "market_events_normalized",
                    "id": verified.anchor_id,
                    "type": event_type,
                    "strength": round(
                        max(
                            self._safe_float((theme.get("score_summary") or {}).get("avg_final_score") or 0.0),
                            self._safe_float(event.get("confidence") or event.get("intensity") or 0.0),
                        ),
                        4,
                    ),
                    "theme_code": str(theme.get("theme_code") or "").strip() or None,
                    "focus_industries": self._normalize_text_list(focus_name, limit=3),
                    "target_symbols": list(target_symbols),
                    "source_doc_uids": list(verified.source_doc_uids),
                    "source_tier": verified.source_tier,
                    "reliability_score": theme.get("reliability_score") or event.get("reliability_score"),
                    "evidence_time": theme.get("evidence_time") or event.get("evidence_time"),
                    "provider_chain": self._normalize_text_list(
                        theme.get("provider_chain") or event.get("provider_chain"),
                        limit=6,
                    ),
                    "verified_event_anchor": True,
                    "validation_summary": verified.validation_summary,
                    "occurrence_status": theme.get("occurrence_status") or event.get("occurrence_status"),
                    "alpha_confirmation_status": theme.get("alpha_confirmation_status")
                    or event.get("alpha_confirmation_status"),
                    "confidence_cap_reason": theme.get("confidence_cap_reason") or event.get("confidence_cap_reason"),
                    "needs_alpha_confirmation": bool(
                        theme.get("needs_alpha_confirmation") or event.get("needs_alpha_confirmation")
                    ),
                    "conflict_count": verified.conflict_count,
                }
                observed_sources = ["market_events_normalized"]
                event_prefilter = self._build_event_prefilter(
                    observed_sources=observed_sources,
                    evidence_summary=str(event.get("summary") or event_name or "").strip(),
                    event_id=event_id,
                    theme_code=str(theme.get("theme_code") or "").strip(),
                    focus_industries=self._normalize_text_list(focus_name, limit=3),
                    event_anchor=event_anchor,
                    confirmation_count=len(observed_sources),
                    anchor_strength=event_anchor.get("strength"),
                    required=True,
                )
                out.append(self._anchored_breakout(event_anchor, event_prefilter, event_id, event_name, focus_name))
        return out

    def _anchored_breakout(
        self,
        event_anchor: dict,
        event_prefilter: dict,
        event_id: str,
        event_name: str,
        focus_name: str,
    ) -> dict:
        event_anchor_id = event_anchor["id"]
        source_doc_uids = event_anchor["source_doc_uids"]
        source_tier = event_anchor["source_tier"]
        validation_summary = event_anchor["validation_summary"]
        conflict_count = event_anchor["conflict_count"]
        target_symbols = event_anchor["target_symbols"]
        event_type = event_anchor["type"]
        research_task = {
            "task_source": "event_driven",
            "preferred_strategy_types": ["event_structure_breakout"],
            "allowed_strategy_types": ["event_structure_breakout"],
            "strategy_preferences": ["event_structure_breakout"],
            "candidate_family": "event_structure_breakout",
            "target_symbols": list(target_symbols),
            "stock_pool": {"selection_mode": "explicit", "symbols": list(target_symbols)},
            "target_symbol_policy": "strict_intersection",
            "universe_expansion_policy": "forbid",
            "validation_focus": "candidate_target_only",
            "focus_industries": list(event_anchor.get("focus_industries") or []),
            "event_id": event_id or None,
            "event_anchor_id": event_anchor_id,
            "source_doc_uids": list(source_doc_uids),
            "source_tier": source_tier,
            "reliability_score": event_anchor.get("reliability_score"),
            "evidence_time": event_anchor.get("evidence_time"),
            "verified_event_anchor": True,
            "event_validation_summary": validation_summary,
            "alpha_confirmation_status": event_anchor.get("alpha_confirmation_status"),
            "confidence_cap_reason": event_anchor.get("confidence_cap_reason"),
            "needs_alpha_confirmation": bool(event_anchor.get("needs_alpha_confirmation")),
            "conflict_count": conflict_count,
            "event_type": event_type,
            "theme_code": event_anchor.get("theme_code"),
            "event_name": event_name,
            "preference_strength": "strong",
            "preference_reason": f"event_anchor:market_events_normalized:{event_anchor.get('id')}",
            "gate_1_representative_count": min(3, len(target_symbols)),
            "synthetic_local_spawn": True,
            "target_pool_source": "event_anchor",
        }
        extras = {
            **self._high_precision_candidate_fields(
                preferred_regime="event_follow_through_with_structure_confirmation",
                avoid_regime="false_breakout_or_post_event_mean_reversion",
                holding_rationale="只在明确事件锚存在后，等待缩量整理与放量突破确认再参与，避免把普通板块热度误当成可审计事件延续。",
                failure_mode={
                    "primary_failure_mode": "false_breakout_after_weak_event_confirmation",
                    "secondary_failure_mode": "event_extension_without_follow_through",
                },
                entry_selectivity="strict_event_breakout",
                max_position_pct=0.14,
                capacity_bucket="mid",
                min_days=3,
                max_days=12,
                entry_bias="event_structure_breakout_confirmation",
                exit_bias="breakout_failure_or_time_stop",
                event_prefilter=event_prefilter,
                candidate_origin="research_signal",
                event_anchor=event_anchor,
                target_pool_source="event_anchor",
            ),
            "research_task": research_task,
            "requested_target_symbols": list(target_symbols),
            "target_symbols": list(target_symbols),
            "stock_pool": {"selection_mode": "explicit", "symbols": list(target_symbols)},
        }
        return self._make(
            "event_structure_breakout",
            self._high_precision_event_structure_breakout_params(),
            f"{focus_name or event_name} 事件锚确认后的高精度结构突破",
            source="event_driven",
            trigger_signal={
                "field": "event_driven",
                "event_id": event_id,
                "event_anchor_id": event_anchor_id,
                "source_doc_uids": list(source_doc_uids),
                "source_tier": source_tier,
                "reliability_score": event_anchor.get("reliability_score"),
                "verified_event_anchor": True,
                "event_validation_summary": validation_summary,
                "alpha_confirmation_status": event_anchor.get("alpha_confirmation_status"),
                "confidence_cap_reason": event_anchor.get("confidence_cap_reason"),
                "needs_alpha_confirmation": bool(event_anchor.get("needs_alpha_confirmation")),
                "conflict_count": conflict_count,
                "event_type": event_type,
                "theme_code": event_anchor.get("theme_code"),
                "target_symbols": list(target_symbols),
            },
            trigger_thresholds=[
                self._threshold("event_id", "!=", "", event_id or None, "事件锚存在"),
                self._threshold("event_target_symbols", ">=", 1, len(target_symbols), "事件目标池可用"),
            ],
            extras=extras,
        )
