"""Resolve tradable symbols, event focus and family alignment."""

from __future__ import annotations

from typing import List, Optional

from ..spawn_policy_registry import get_event_focus_targets_by_keyword
from ..targets import _is_index_reference_code, _normalize_target_codes
from .anchors import EventAnchors


class SnapshotTargets(EventAnchors):
    _EVENT_FOCUS_TARGETS_BY_KEYWORD = get_event_focus_targets_by_keyword()
    _SNAPSHOT_TARGET_SYMBOL_BUDGET_BY_TYPE = {
        "momentum": 3,
        "ma_cross": 3,
        "rsi": 3,
        "volatility_breakout": 3,
        "event_structure_breakout": 3,
        "gap_fill": 2,
        "mean_reversion_short": 2,
        "value_factor": 4,
        "quality_factor": 4,
        "growth_factor": 4,
        "multi_factor": 4,
        "macro_timing": 4,
        "sector_rotation": 4,
        "north_capital_track": 3,
        "margin_divergence": 3,
    }
    _SNAPSHOT_TARGET_FAMILY_ALIASES = {
        "momentum": ("momentum", "ma_cross", "growth_factor"),
        "ma_cross": ("ma_cross", "momentum", "quality_factor"),
        "rsi": ("rsi", "gap_fill", "mean_reversion_short", "value_factor"),
        "volatility_breakout": ("volatility_breakout", "event_structure_breakout", "momentum", "ma_cross"),
        "event_structure_breakout": (
            "event_structure_breakout",
            "volatility_breakout",
            "momentum",
            "north_capital_track",
        ),
        "gap_fill": ("gap_fill", "rsi", "mean_reversion_short"),
        "mean_reversion_short": ("mean_reversion_short", "rsi", "gap_fill", "value_factor"),
        "value_factor": ("value_factor", "quality_factor", "multi_factor"),
        "quality_factor": ("quality_factor", "value_factor", "multi_factor"),
        "growth_factor": ("growth_factor", "momentum", "quality_factor"),
        "multi_factor": ("multi_factor", "quality_factor", "value_factor", "growth_factor"),
        "macro_timing": ("macro_timing", "quality_factor", "value_factor", "ma_cross"),
        "sector_rotation": ("sector_rotation", "north_capital_track", "quality_factor", "ma_cross"),
        "north_capital_track": ("north_capital_track", "sector_rotation", "quality_factor", "growth_factor"),
        "margin_divergence": ("margin_divergence", "sector_rotation", "value_factor", "quality_factor"),
    }

    @classmethod
    def _focus_industry_target_symbols(
        cls,
        strategy_type: str,
        candidate: Optional[dict],
        snapshot: Optional[dict],
        *,
        limit: int,
    ) -> List[str]:
        if str(strategy_type or "").strip().lower() != "event_structure_breakout":
            return []
        payload = dict(candidate or {})
        hints = cls._normalize_text_list(
            dict(payload.get("event_prefilter") or {}).get("focus_industries"),
            dict(payload.get("research_task") or {}).get("focus_industries"),
            dict(payload.get("research_task") or {}).get("hot_sectors"),
            dict(snapshot or {}).get("hot_sectors"),
            limit=4,
        )
        selected: List[str] = []
        seen: set[str] = set()
        for hint in hints:
            lowered = hint.lower()
            for keyword, codes in cls._EVENT_FOCUS_TARGETS_BY_KEYWORD.items():
                normalized_keyword = str(keyword or "").strip().lower()
                if not normalized_keyword:
                    continue
                if normalized_keyword not in lowered and lowered not in normalized_keyword:
                    continue
                for code in codes:
                    token = str(code or "").strip()
                    if not token or token in seen:
                        continue
                    seen.add(token)
                    selected.append(token)
        return _normalize_target_codes(selected, limit=limit)

    @classmethod
    def _event_anchor_target_symbols(
        cls,
        strategy_type: str,
        candidate: Optional[dict],
        snapshot: Optional[dict],
        *,
        limit: int,
    ) -> List[str]:
        if str(strategy_type or "").strip().lower() != "event_structure_breakout":
            return []
        payload = dict(candidate or {})
        event_prefilter = dict(payload.get("event_prefilter") or {})
        event_anchor = dict(event_prefilter.get("event_anchor") or payload.get("event_anchor") or {})
        if not event_anchor:
            event_anchor = cls._snapshot_event_anchor(
                snapshot,
                source=str(dict(payload.get("generation_reason") or {}).get("source") or ""),
                trigger_signal=dict(payload.get("trigger_signal") or {}),
            )
        return _normalize_target_codes(event_anchor.get("target_symbols"), limit=limit)

    @staticmethod
    def _is_tradable_target_code(code: str) -> bool:
        """PR-U1: 判断股票代码是否适合作为策略目标。

        排除：
        - 北交所（920xxx、8xxxxx）—— 流动性极差
        - B 股（200xxx、900xxx）—— 外币计价
        """
        c = str(code or "").strip()
        if _is_index_reference_code(c):
            return False
        if not c or len(c) < 6:
            return False
        if c.startswith("920") or c.startswith("8"):
            return False
        if c.startswith("200") or c.startswith("900"):
            return False
        return True

    @classmethod
    def _snapshot_target_symbol_budget(cls, strategy_type: str) -> int:
        normalized = str(strategy_type or "").strip().lower()
        return max(0, int(cls._SNAPSHOT_TARGET_SYMBOL_BUDGET_BY_TYPE.get(normalized, 0) or 0))

    @classmethod
    def _snapshot_target_family_aliases(cls, strategy_type: str) -> tuple[str, ...]:
        normalized = str(strategy_type or "").strip().lower()
        aliases = cls._SNAPSHOT_TARGET_FAMILY_ALIASES.get(normalized)
        if aliases:
            return tuple(str(item).strip().lower() for item in aliases if str(item).strip())
        return (normalized,) if normalized else tuple()

    @classmethod
    def _snapshot_target_symbols(cls, strategy_type: str, snapshot: dict) -> List[str]:
        budget = cls._snapshot_target_symbol_budget(strategy_type)
        aliases = cls._snapshot_target_family_aliases(strategy_type)
        if budget <= 0 or not aliases:
            return []

        allocation = dict(cls._factor_research(snapshot).get("stock_family_allocation") or {})
        ranked_matches: list[tuple[float, str]] = []
        for raw_code, raw_item in allocation.items():
            code = str(raw_code or "").strip()
            payload = dict(raw_item or {})
            if not code:
                continue
            plans = [dict(plan or {}) for plan in list(payload.get("family_plans") or []) if isinstance(plan, dict)]
            families = [
                str(item or "").strip().lower()
                for item in list(payload.get("families") or [])
                if str(item or "").strip()
            ]

            matched_alias_index: Optional[int] = None
            matched_rank: Optional[int] = None
            matched_budget = 0.0
            matched_penalty = 0.0
            for alias_index, alias in enumerate(aliases):
                if plans:
                    for fallback_rank, plan in enumerate(plans, 1):
                        family = str(plan.get("family") or "").strip().lower()
                        if family != alias:
                            continue
                        matched_alias_index = alias_index
                        matched_rank = max(1, int(plan.get("family_rank") or fallback_rank))
                        matched_budget = max(
                            0.0,
                            min(
                                cls._safe_float(plan.get("budget_weight") or plan.get("budget")),
                                1.0,
                            ),
                        )
                        matched_penalty = max(
                            0.0,
                            min(cls._safe_float(plan.get("failure_penalty")), 1.0),
                        )
                        break
                    if matched_alias_index is not None:
                        break
                elif alias in families:
                    matched_alias_index = alias_index
                    matched_rank = max(1, families.index(alias) + 1)
                    break
            if matched_alias_index is None:
                continue

            # PR-U1: 排除不适合做策略目标的股票（北交所、B股、老三板）
            if not cls._is_tradable_target_code(code):
                continue

            priority = max(0.0, min(cls._safe_float(payload.get("priority")), 1.0))
            top_family = str(payload.get("top_family") or "").strip().lower()
            source_bonus = (
                1.5 if str(payload.get("source_mode") or "").strip().lower() == "stock_universe_projection" else 0.0
            )
            alias_bonus = max(0.0, 8.0 - matched_alias_index * 2.0)
            rank_bonus = max(0.0, 16.0 - (max(1, int(matched_rank or 1)) - 1) * 4.0)
            exact_bonus = 4.0 if top_family == str(strategy_type or "").strip().lower() else 0.0
            score = (
                priority * 100.0
                + alias_bonus
                + rank_bonus
                + matched_budget * 10.0
                - matched_penalty * 12.0
                + source_bonus
                + exact_bonus
            )
            ranked_matches.append((round(score, 4), code))

        ranked_matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return _normalize_target_codes([code for _score, code in ranked_matches], limit=budget)

    @classmethod
    def _apply_snapshot_target_alignment(cls, candidate: dict, snapshot: dict) -> dict:
        item = dict(candidate or {})
        if not item:
            return {}
        strategy_type = str(item.get("strategy_type") or "").strip().lower()
        if not strategy_type:
            return item
        existing_targets = _normalize_target_codes(
            [
                item.get("requested_target_symbols"),
                item.get("target_symbols"),
                item.get("stock_pool"),
                dict(item.get("research_task") or {}).get("target_symbols"),
                dict(item.get("research_task") or {}).get("stock_pool"),
            ],
            limit=12,
        )
        if existing_targets:
            return item

        target_pool_source = str(item.get("target_pool_source") or "").strip().lower() or None
        target_symbols = cls._event_anchor_target_symbols(
            strategy_type,
            item,
            snapshot,
            limit=max(1, cls._snapshot_target_symbol_budget(strategy_type)),
        )
        if target_symbols:
            target_pool_source = "event_anchor"
        if not target_symbols and strategy_type != "event_structure_breakout":
            target_symbols = cls._snapshot_target_symbols(strategy_type, snapshot)
            if target_symbols:
                target_pool_source = "explicit_task"
        if not target_symbols:
            target_symbols = cls._focus_industry_target_symbols(
                strategy_type,
                item,
                snapshot,
                limit=max(1, cls._snapshot_target_symbol_budget(strategy_type)),
            )
            if target_symbols:
                target_pool_source = "static_fallback"
        if not target_symbols:
            return item

        candidate_family = str(item.get("candidate_family") or strategy_type).strip().lower() or strategy_type
        focus_industries = cls._normalize_text_list(
            dict(item.get("event_prefilter") or {}).get("focus_industries"),
            dict(item.get("research_task") or {}).get("focus_industries"),
            dict(snapshot or {}).get("hot_sectors"),
            limit=3,
        )
        research_task = {
            **dict(item.get("research_task") or {}),
            "task_source": "snapshot",
            "preferred_strategy_types": [strategy_type],
            "allowed_strategy_types": [strategy_type],
            "strategy_preferences": [strategy_type],
            "candidate_family": candidate_family,
            "target_symbols": list(target_symbols),
            "stock_pool": {"selection_mode": "explicit", "symbols": list(target_symbols)},
            "target_symbol_policy": "strict_intersection",
            "universe_expansion_policy": "forbid",
            "validation_focus": "candidate_target_only",
            "focus_industries": list(focus_industries),
            "preference_strength": "soft",
            "preference_reason": f"snapshot_local_spawn:{strategy_type}",
            "gate_1_representative_count": min(3, len(target_symbols)),
            "synthetic_local_spawn": True,
            "target_pool_source": target_pool_source or "explicit_task",
        }
        tags = list(item.get("tags") or [])
        for tag in ("targeted_universe", "synthetic_local_spawn"):
            if tag not in tags:
                tags.append(tag)

        return {
            **item,
            "candidate_family": candidate_family,
            "research_task": research_task,
            "requested_target_symbols": list(target_symbols),
            "target_symbols": list(target_symbols),
            "stock_pool": {"selection_mode": "explicit", "symbols": list(target_symbols)},
            "target_pool_source": target_pool_source or "explicit_task",
            "tags": tags,
        }
