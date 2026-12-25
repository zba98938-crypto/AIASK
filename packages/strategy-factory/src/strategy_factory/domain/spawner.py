"""策略工厂候选生成。"""


from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .constants import (
    CATEGORY_MINIMUMS,
    SPAWNER_EVENT_SOURCE_BASE_CAP,
    SPAWNER_EVENT_SOURCE_SUPPLEMENTAL_BONUS,
    SPAWNER_EVENT_FILL_BUDGET_MAX,
    SPAWNER_FILL_BUDGET_MAX,
    SPAWNER_TARGET_TOTAL,
)
from .market_evidence import apply_evidence_first_candidate
from .parameter_distribution_registry import ParameterDistributionRegistry
from .spawn_policy_registry import (
    get_event_focus_targets_by_keyword,
    get_event_ready_source_weights,
    get_spawn_policy_version,
)
from .targets import _normalize_target_codes
from .spawning.events import EventSignals
from .spawning.factors import FactorSignals
from .spawning.market import MarketSignals
from .spawning.targets import SnapshotTargets
from .spawning.report import SpawnReporting


class StrategySpawner(EventSignals, FactorSignals, MarketSignals, SnapshotTargets, SpawnReporting):
    """根据每日数据快照生成候选策略。"""
    _EVENT_FOCUS_TARGETS_BY_KEYWORD = get_event_focus_targets_by_keyword()
    _rejection_memory: set = set()
    _REJECTION_MEMORY_SIZE = 200

    def __init__(self):
        self.policy_version = get_spawn_policy_version()
        self.last_report: dict = {
            "summary": {
                "policy_version": self.policy_version,
                "candidate_count": 0,
                "source_counts": {},
                "strategy_type_counts": {},
                "quota_fill_count": 0,
                "signal_trigger_count": 0,
                "threshold_hit_count": 0,
                "parameter_source_counts": {},
                "quota_fill_mode_counts": {},
                "quota_fill_quality_counts": {},
                "historical_distribution_count": 0,
                "historical_guided_quota_fill_count": 0,
                "signal_aligned_quota_fill_count": 0,
                "no_signal_quota_fill_count": 0,
                "effective_quota_fill_count": 0,
            }
        }

    def get_last_report(self) -> dict:
        return self.last_report

    @classmethod
    def record_rejections(cls, rejected_candidates: list):
        """Record rejected candidate signatures to avoid regenerating them."""
        for candidate in (rejected_candidates or []):
            sig = cls._quick_signature(candidate)
            if sig:
                cls._rejection_memory.add(sig)
        # Keep memory bounded
        if len(cls._rejection_memory) > cls._REJECTION_MEMORY_SIZE:
            excess = len(cls._rejection_memory) - cls._REJECTION_MEMORY_SIZE
            # Remove oldest (set doesn't preserve order, so just trim)
            for _ in range(excess):
                cls._rejection_memory.pop()

    @staticmethod
    def _quick_signature(candidate: dict) -> str:
        """Generate a lightweight signature for quick comparison."""
        if not candidate:
            return ""
        strategy_type = str(candidate.get("strategy_type") or "").strip()
        params = candidate.get("params") or {}
        # Use only key numeric params rounded to reduce jitter noise
        key_items = []
        for k in sorted(list(params.keys())[:6]):
            v = params[k]
            if isinstance(v, (int, float)):
                key_items.append(f"{k}:{round(float(v), 1)}")
        return f"{strategy_type}|{'|'.join(key_items)}" if strategy_type else ""

    def spawn(self, snapshot: dict) -> List[dict]:
        event_ready = self._event_research_ready(snapshot)
        event_ready_supplemental = self._event_ready_supports_local_fill(snapshot)
        source_batches = self._build_signal_batches(snapshot)
        signal_candidates, source_raw_counts, source_budget_caps, source_budget_weights = self._merge_signal_batches(
            source_batches,
            event_ready=event_ready,
            event_ready_supplemental=event_ready_supplemental,
        )
        signal_candidates, signal_feedback_summary = self._apply_family_feedback_to_signal_candidates(
            snapshot,
            signal_candidates,
        )
        signal_candidates += self._expand_signal_variants(snapshot, signal_candidates)
        quota_candidates = self._fill_gaps(snapshot, signal_candidates)
        candidates = [
            self._apply_snapshot_target_alignment(candidate, snapshot)
            for candidate in [*signal_candidates, *quota_candidates]
        ]
        candidates = [
            apply_evidence_first_candidate(candidate, snapshot=snapshot)
            for candidate in candidates
        ]
        self.last_report = self._build_spawn_report(
            candidates,
            event_ready=event_ready,
            event_ready_supplemental=event_ready_supplemental,
            source_raw_counts=source_raw_counts,
            source_budget_caps=source_budget_caps,
            source_budget_weights=source_budget_weights,
            signal_feedback_summary=signal_feedback_summary,
        )
        return candidates

    def _build_signal_batches(self, snapshot: dict) -> Dict[str, List[dict]]:
        return {
            "event_driven": self._from_event_driven(snapshot),
            "fear_greed": self._from_fear_greed(snapshot),
            "factor_ic": self._from_factor_ic(snapshot),
            "factor_pool": self._from_factor_pool(snapshot),
            "volatility": self._from_volatility(snapshot),
            "fund_flow": self._from_fund_flow(snapshot),
        }

    def _apply_family_feedback_to_signal_candidates(
        self,
        snapshot: dict,
        signal_candidates: List[dict],
    ) -> tuple[List[dict], dict]:
        candidates = [dict(item or {}) for item in list(signal_candidates or []) if isinstance(item, dict)]
        if not candidates:
            return [], {
                "signal_feedback_limited_count": 0,
                "signal_feedback_limited_type_counts": {},
                "signal_feedback_factor_by_type": {},
            }

        type_counts: Dict[str, int] = {}
        type_labels: Dict[str, str] = {}
        type_has_governed_signal: Dict[str, bool] = {}
        for item in candidates:
            strategy_type = str(item.get("strategy_type") or "").strip()
            if not strategy_type:
                continue
            normalized = strategy_type.lower()
            type_counts[normalized] = type_counts.get(normalized, 0) + 1
            type_labels.setdefault(normalized, strategy_type)
            generation_source = str(dict(item.get("generation_reason") or {}).get("source") or "").strip().lower()
            if (
                generation_source == "factor_pool"
                or str(item.get("factor_pool_factor_id") or "").strip()
                or str(item.get("source_candidate_artifact_id") or "").strip()
            ):
                type_has_governed_signal[normalized] = True

        allowed_by_type: Dict[str, int] = {}
        factor_by_type: Dict[str, float] = {}
        for normalized, count in type_counts.items():
            label = type_labels.get(normalized, normalized)
            factor = self._family_negative_feedback_factor(label, snapshot)
            factor_by_type[normalized] = factor
            if factor >= 1.0:
                allowed_by_type[normalized] = count
            elif factor <= 0:
                allowed_by_type[normalized] = 0
            else:
                allowed_by_type[normalized] = max(0, int(round(count * factor)))
            if (
                allowed_by_type.get(normalized, 0) <= 0
                and factor > 0
                and bool(type_has_governed_signal.get(normalized))
            ):
                allowed_by_type[normalized] = 1

        kept: List[dict] = []
        kept_counts: Dict[str, int] = {}
        filtered_counts: Dict[str, int] = {}
        for item in candidates:
            strategy_type = str(item.get("strategy_type") or "").strip()
            normalized = strategy_type.lower()
            if not normalized:
                kept.append(item)
                continue
            allowed = allowed_by_type.get(normalized, type_counts.get(normalized, 0))
            current = kept_counts.get(normalized, 0)
            if current < allowed:
                kept.append(item)
                kept_counts[normalized] = current + 1
                continue
            filtered_counts[strategy_type] = filtered_counts.get(strategy_type, 0) + 1

        limited_factors = {
            type_labels.get(normalized, normalized): round(float(factor), 4)
            for normalized, factor in factor_by_type.items()
            if factor < 1.0
        }
        return kept, {
            "signal_feedback_limited_count": sum(filtered_counts.values()),
            "signal_feedback_limited_type_counts": filtered_counts,
            "signal_feedback_factor_by_type": limited_factors,
        }

    @staticmethod
    def _event_ready_source_cap(*, event_ready_supplemental: bool) -> int:
        return max(0, SPAWNER_EVENT_SOURCE_BASE_CAP + (SPAWNER_EVENT_SOURCE_SUPPLEMENTAL_BONUS if event_ready_supplemental else 0))

    @staticmethod
    def _event_ready_source_weights(*, event_ready_supplemental: bool) -> Dict[str, float]:
        return get_event_ready_source_weights(
            event_ready_supplemental=event_ready_supplemental
        )

    @staticmethod
    def _weighted_source_cap(raw_count: int, *, weight: float, minimum_floor: int) -> int:
        if raw_count <= 0:
            return 0
        scaled = int(round(raw_count * max(0.0, weight)))
        return max(1, min(raw_count, max(minimum_floor, scaled)))

    @classmethod
    def _merge_signal_batches(
        cls,
        source_batches: Dict[str, List[dict]],
        *,
        event_ready: bool,
        event_ready_supplemental: bool,
    ) -> tuple[List[dict], Dict[str, int], Dict[str, Optional[int]], Dict[str, Optional[float]]]:
        source_raw_counts = {source: len(list(items or [])) for source, items in dict(source_batches or {}).items()}
        if not event_ready:
            ordered = [
                *list(source_batches.get("event_driven") or []),
                *list(source_batches.get("fear_greed") or []),
                *list(source_batches.get("factor_ic") or []),
                *list(source_batches.get("factor_pool") or []),
                *list(source_batches.get("volatility") or []),
                *list(source_batches.get("fund_flow") or []),
            ]
            return (
                ordered,
                source_raw_counts,
                {source: None for source in source_raw_counts},
                {source: None for source in source_raw_counts},
            )

        local_source_floor = cls._event_ready_source_cap(event_ready_supplemental=event_ready_supplemental)
        source_weights = cls._event_ready_source_weights(event_ready_supplemental=event_ready_supplemental)
        capped_batches: Dict[str, List[dict]] = {}
        source_budget_caps: Dict[str, Optional[int]] = {}
        source_budget_weights: Dict[str, Optional[float]] = {}

        for source in ("event_driven", "fear_greed", "factor_ic", "factor_pool", "volatility", "fund_flow"):
            items = list(source_batches.get(source) or [])
            weight = float(source_weights.get(source, 1.0) or 0.0)
            if source in {"event_driven", "factor_ic", "factor_pool"}:
                capped_batches[source] = items
                source_budget_caps[source] = None
                source_budget_weights[source] = weight
                continue
            cap = cls._weighted_source_cap(
                len(items),
                weight=weight,
                minimum_floor=local_source_floor,
            )
            capped_batches[source] = items[:cap]
            source_budget_caps[source] = cap
            source_budget_weights[source] = weight

        ordered = [
            *capped_batches["event_driven"],
            *capped_batches["fear_greed"],
            *capped_batches["factor_ic"],
            *capped_batches["factor_pool"],
            *capped_batches["volatility"],
            *capped_batches["fund_flow"],
        ]
        return ordered, source_raw_counts, source_budget_caps, source_budget_weights

    @staticmethod
    def _event_research_ready(snapshot: dict) -> bool:
        event_driven = dict(snapshot.get("event_driven") or {})
        return bool(int(event_driven.get("event_count") or 0) or int(event_driven.get("tasks_ready_count") or 0))

    @staticmethod
    def _event_ready_supports_local_fill(snapshot: dict) -> bool:
        strong_factor_count = len(StrategySpawner._strong_rising_factor_names(snapshot, minimum_ic=0.04))
        fear_greed = float(snapshot.get("fear_greed_index") or 50.0)
        volatility = float(dict(snapshot.get("fg_components") or {}).get("volatility") or 50.0)
        north_3d = abs(float(snapshot.get("north_fund_3d_net") or 0.0)) >= 5_000_000_000
        margin_5d = abs(float(snapshot.get("margin_5d_change_pct") or 0.0)) >= 2.0
        extreme_fg = abs(fear_greed - 50.0) >= 18.0
        extreme_volatility = volatility <= 35.0 or volatility >= 65.0
        return bool(strong_factor_count or extreme_fg or extreme_volatility or north_3d or margin_5d)

    @classmethod
    def _preferred_fill_types(cls, snapshot: dict, current_counts: Optional[Dict[str, int]] = None) -> List[str]:
        preferred: List[str] = []

        def add(*types: str) -> None:
            for strategy_type in types:
                if strategy_type in CATEGORY_MINIMUMS and strategy_type not in preferred:
                    preferred.append(strategy_type)

        fear_greed = int(snapshot.get("fear_greed_index") or 50)
        if fear_greed <= 35:
            add("rsi", "gap_fill", "mean_reversion_short", "quality_factor", "macro_timing")
        elif fear_greed >= 65:
            add("event_structure_breakout", "growth_factor", "quality_factor", "north_capital_track", "sector_rotation", "volatility_breakout")
        else:
            add("event_structure_breakout", "quality_factor", "north_capital_track", "sector_rotation", "gap_fill", "ma_cross")

        north_3d = float(snapshot.get("north_fund_3d_net") or 0.0)
        if north_3d >= 5_000_000_000:
            add("north_capital_track", "quality_factor", "growth_factor", "sector_rotation")
        elif north_3d <= -5_000_000_000:
            add("value_factor", "macro_timing", "rsi", "quality_factor")

        margin_5d = float(snapshot.get("margin_5d_change_pct") or 0.0)
        if margin_5d >= 2.0:
            add("event_structure_breakout", "volatility_breakout", "sector_rotation", "north_capital_track")
        elif margin_5d <= -2.0:
            add("rsi", "gap_fill", "value_factor")

        add(*cls._factor_preferred_strategy_types(snapshot))

        event_driven = dict(snapshot.get("event_driven") or {})
        if int(event_driven.get("event_count") or 0) > 0 or int(event_driven.get("tasks_ready_count") or 0) > 0:
            add("event_structure_breakout", "quality_factor", "north_capital_track", "sector_rotation", "gap_fill")

        if not preferred:
            add("event_structure_breakout", "quality_factor", "north_capital_track", "gap_fill", "ma_cross")

        counts = current_counts or {}
        return sorted(preferred, key=lambda strategy_type: (int(counts.get(strategy_type) or 0), preferred.index(strategy_type)))

    @staticmethod
    def _quota_fill_budget(snapshot: dict, signal_candidate_count: int) -> int:
        completeness = dict(snapshot.get("completeness") or {})
        completion_ratio = float(completeness.get("completion_ratio") or 1.0)
        event_ready = StrategySpawner._event_research_ready(snapshot)
        has_historical_distribution = ParameterDistributionRegistry.from_snapshot(snapshot).has_any_distribution()
        target_total = SPAWNER_TARGET_TOTAL
        if completion_ratio < 1.0:
            target_total = min(target_total, max(4, int(round(SPAWNER_TARGET_TOTAL * 0.75))))
        budget = max(0, target_total - max(0, int(signal_candidate_count or 0)))
        if event_ready:
            if signal_candidate_count <= 0 or not StrategySpawner._event_ready_supports_local_fill(snapshot):
                return 0
            return min(budget, SPAWNER_EVENT_FILL_BUDGET_MAX)
        if signal_candidate_count <= 0 and not has_historical_distribution:
            return min(budget, 1)
        return min(budget, SPAWNER_FILL_BUDGET_MAX)

    @staticmethod
    def _signal_expansion_budget(snapshot: dict, signal_candidate_count: int) -> int:
        if signal_candidate_count <= 0:
            return 0
        remaining = max(0, SPAWNER_TARGET_TOTAL - max(0, int(signal_candidate_count or 0)))
        if remaining <= 0:
            return 0
        strong_factor_count = len(StrategySpawner._strong_rising_factor_names(snapshot, minimum_ic=0.04))
        extreme_fg = abs(float(snapshot.get("fear_greed_index") or 50.0) - 50.0) >= 18.0
        north_3d = abs(float(snapshot.get("north_fund_3d_net") or 0.0)) >= 5_000_000_000
        margin_5d = abs(float(snapshot.get("margin_5d_change_pct") or 0.0)) >= 2.0
        signal_strength = strong_factor_count + int(extreme_fg) + int(north_3d) + int(margin_5d)
        if signal_strength <= 0:
            return 0
        return min(remaining, SPAWNER_FILL_BUDGET_MAX, max(1, signal_strength + 1))

    def _expand_signal_variants(self, snapshot: dict, signal_candidates: List[dict]) -> List[dict]:
        expansion_budget = self._signal_expansion_budget(snapshot, len(signal_candidates))
        if expansion_budget <= 0:
            return []
        parameter_registry = ParameterDistributionRegistry.from_snapshot(snapshot)

        current_counts = self._generated_type_counts(signal_candidates)
        threshold_hits: Dict[str, int] = {}
        preferred_types = self._preferred_fill_types(snapshot, current_counts)
        for item in list(signal_candidates or []):
            strategy_type = str(item.get("strategy_type") or "").strip()
            if not strategy_type:
                continue
            threshold_hits[strategy_type] = threshold_hits.get(strategy_type, 0) + len(item.get("trigger_thresholds") or [])

        ranked_types = sorted(
            current_counts.keys(),
            key=lambda strategy_type: (
                int(current_counts.get(strategy_type) or 0),
                int(threshold_hits.get(strategy_type) or 0),
                -(preferred_types.index(strategy_type) if strategy_type in preferred_types else len(preferred_types)),
            ),
            reverse=True,
        )
        if not ranked_types:
            return []

        existing_keys = {
            (
                str(item.get("strategy_type") or ""),
                json.dumps(item.get("params") or {}, sort_keys=True, ensure_ascii=False, default=str),
            )
            for item in list(signal_candidates or [])
        }
        out: List[dict] = []
        variation_counts: Dict[str, int] = {}

        for strategy_type in ranked_types:
            if len(out) >= expansion_budget:
                break
            generation_cap = self._local_generation_cap(strategy_type)
            existing_total_for_type = int(current_counts.get(strategy_type) or 0) + int(variation_counts.get(strategy_type) or 0)
            if generation_cap is not None and existing_total_for_type >= generation_cap:
                continue
            desired_variants = min(
                3,
                max(
                    1,
                    int(current_counts.get(strategy_type) or 0) - 1 + (1 if int(threshold_hits.get(strategy_type) or 0) >= 3 else 0),
                ),
            )
            # PR-S12: 按负反馈系数缩减（最少 0，跳过该 type）
            feedback_factor = self._family_negative_feedback_factor(strategy_type, snapshot)
            desired_variants = max(0, int(round(desired_variants * feedback_factor)))
            if generation_cap is not None:
                desired_variants = min(desired_variants, max(0, generation_cap - existing_total_for_type))
            if desired_variants <= 0:
                continue
            for _ in range(desired_variants):
                if len(out) >= expansion_budget:
                    break
                slot_index = int(current_counts.get(strategy_type) or 0) + int(variation_counts.get(strategy_type) or 0)
                params, parameter_source, parameter_sample_count = self._resolved_varied_defaults(
                    strategy_type,
                    slot_index,
                    snapshot=snapshot,
                    registry=parameter_registry,
                )
                key = (strategy_type, json.dumps(params or {}, sort_keys=True, ensure_ascii=False, default=str))
                if key in existing_keys:
                    continue
                existing_keys.add(key)
                variation_counts[strategy_type] = int(variation_counts.get(strategy_type) or 0) + 1
                candidate = self._make(
                    strategy_type,
                    params,
                    f"{strategy_type} 强信号延展参数变体#{variation_counts[strategy_type]}",
                    source="signal_variation",
                    trigger_signal={
                        "field": f"signal_type_counts.{strategy_type}",
                        "value": int(current_counts.get(strategy_type) or 0),
                        "threshold_hits": int(threshold_hits.get(strategy_type) or 0),
                        "parameter_source": parameter_source,
                    },
                    trigger_thresholds=[
                        self._threshold(
                            f"signal_type_counts.{strategy_type}",
                            ">=",
                            1,
                            int(current_counts.get(strategy_type) or 0),
                            "强信号变体扩容",
                        )
                    ],
                )
                candidate["parameter_source"] = parameter_source
                candidate["parameter_sample_count"] = parameter_sample_count
                out.append(candidate)
        return out

    @classmethod
    def _coverage_fill_priority(cls, current_candidates: Optional[List[dict]]) -> List[str]:
        debt = cls._diversification_debt(current_candidates)
        preferred: List[str] = []

        def add(*types: str) -> None:
            for strategy_type in types:
                if strategy_type in CATEGORY_MINIMUMS and strategy_type not in preferred:
                    preferred.append(strategy_type)

        for item in debt:
            if item == "quality_defensive":
                add("quality_factor", "value_factor")
            elif item == "mean_reversion":
                add("gap_fill", "mean_reversion_short", "rsi")
            elif item == "flow_rotation":
                add("north_capital_track", "sector_rotation")
        return preferred

    def _fill_gaps(self, snapshot: dict, current_candidates: Optional[List[dict]] = None) -> List[dict]:
        current_candidates = list(current_candidates or [])
        current_counts = self._generated_type_counts(current_candidates)
        fill_budget = self._quota_fill_budget(snapshot, len(current_candidates))
        if fill_budget <= 0:
            return []
        parameter_registry = ParameterDistributionRegistry.from_snapshot(snapshot)

        preferred_types = list(
            dict.fromkeys(
                [
                    *self._coverage_fill_priority(current_candidates),
                    *self._preferred_fill_types(snapshot, current_counts),
                ]
            )
        )
        preferred_types = sorted(
            preferred_types,
            key=lambda strategy_type: (
                -int(parameter_registry.sample_count(strategy_type) or 0),
                preferred_types.index(strategy_type),
            ),
        )
        out: List[dict] = []
        fill_counts: Dict[str, int] = {}

        def maybe_add(strategy_type: str, preferred_rank: int) -> bool:
            if strategy_type == "momentum":
                return False
            event_prefilter = {}
            event_anchor: dict[str, Any] = {}
            if strategy_type == "event_structure_breakout":
                event_prefilter = self._snapshot_event_prefilter(
                    snapshot,
                    source="quota_fill",
                    trigger_signal={"field": "quota_fill", "strategy_type": strategy_type},
                )
                event_anchor = dict(event_prefilter.get("event_anchor") or {})
                if not self._event_anchor_has_explicit_source(event_anchor):
                    return False
                if not event_prefilter.get("passed"):
                    return False
            current = int(current_counts.get(strategy_type) or 0) + int(fill_counts.get(strategy_type) or 0)
            desired_generated_count = 1 if preferred_rank > 2 else 2
            original_desired_generated_count = desired_generated_count
            feedback_factor = self._family_negative_feedback_factor(strategy_type, snapshot)
            if feedback_factor <= 0:
                return False
            desired_generated_count = max(0, int(round(desired_generated_count * feedback_factor)))
            if desired_generated_count <= 0:
                return False
            generation_cap = self._local_generation_cap(strategy_type)
            if generation_cap is not None:
                desired_generated_count = min(desired_generated_count, generation_cap)
                if current >= generation_cap:
                    return False
            if current >= desired_generated_count:
                return False
            existing_total = len(current_candidates) + len(out)
            existing_trend = self._trend_cluster_count(current_candidates) + self._trend_cluster_count(out)
            if strategy_type in self._TREND_CLUSTER_TYPES and existing_total > 0 and existing_trend / existing_total >= 0.5:
                return False
            projected_total = len(current_candidates) + len(out) + 1
            projected_trend = (
                self._trend_cluster_count(current_candidates)
                + self._trend_cluster_count(out)
                + (1 if strategy_type in self._TREND_CLUSTER_TYPES else 0)
            )
            if strategy_type in self._TREND_CLUSTER_TYPES and projected_total > 0 and projected_trend / projected_total > 0.5:
                return False
            slot_index = int(fill_counts.get(strategy_type) or 0) + 1
            params, parameter_source, parameter_sample_count = self._resolved_varied_defaults(
                strategy_type,
                slot_index - 1,
                snapshot=snapshot,
                registry=parameter_registry,
            )
            fill_source_mode = self._quota_fill_source_mode(
                strategy_type,
                snapshot=snapshot,
                current_candidates=current_candidates,
                parameter_source=parameter_source,
                parameter_sample_count=parameter_sample_count,
            )
            fill_quality_tier = self._quota_fill_quality_tier(fill_source_mode)
            quota_fill = {
                "strategy_type": strategy_type,
                "current_count": int(current_counts.get(strategy_type) or 0),
                "minimum_required": CATEGORY_MINIMUMS.get(strategy_type, 0),
                "desired_generated_count": desired_generated_count,
                "original_desired_generated_count": original_desired_generated_count,
                "feedback_factor": feedback_factor,
                "feedback_limited": feedback_factor < 1.0,
                "fill_budget": fill_budget,
                "preferred_rank": preferred_rank,
                "slot_index": slot_index,
                "parameter_source": parameter_source,
                "parameter_sample_count": parameter_sample_count,
                "fill_source_mode": fill_source_mode,
                "fill_quality_tier": fill_quality_tier,
            }
            extras = None
            if strategy_type == "event_structure_breakout":
                extras = self._high_precision_candidate_fields(
                    preferred_regime="event_follow_through_with_structure_confirmation",
                    avoid_regime="false_breakout_or_post_event_mean_reversion",
                    holding_rationale="只在公告/资金/板块催化先行确认后，再等待缩量整理与放量突破的结构延续段参与，避免把无催化噪声突破误判成事件延续。",
                    failure_mode={
                        "primary_failure_mode": "breakout_without_external_catalyst",
                        "secondary_failure_mode": "false_breakout_after_weak_event_confirmation",
                    },
                    entry_selectivity="strict_event_breakout",
                    max_position_pct=0.14,
                    capacity_bucket="mid",
                    min_days=3,
                    max_days=12,
                    entry_bias="event_structure_breakout_confirmation",
                    exit_bias="breakout_failure_or_time_stop",
                    event_prefilter=event_prefilter,
                    candidate_origin="anchored_quota_fill",
                    event_anchor=event_anchor,
                    target_pool_source=(
                        "event_anchor"
                        if _normalize_target_codes(event_anchor.get("target_symbols"), limit=6)
                        else "static_fallback"
                    ),
                )
            candidate = self._make(
                strategy_type,
                params,
                f"{strategy_type}研究信号不足，按市场状态补位#{slot_index}",
                source="quota_fill",
                trigger_signal={
                    "field": f"generated_type_counts.{strategy_type}",
                    "value": int(current_counts.get(strategy_type) or 0),
                    "parameter_source": parameter_source,
                    "fill_source_mode": fill_source_mode,
                },
                trigger_thresholds=[
                    self._threshold(
                        f"generated_type_counts.{strategy_type}",
                        "<",
                        desired_generated_count,
                        int(current_counts.get(strategy_type) or 0),
                        "研究候选补位阈值",
                    )
                ],
                quota_fill=quota_fill,
                kind="quota_fill",
                extras=extras,
            )
            candidate["parameter_source"] = parameter_source
            candidate["parameter_sample_count"] = parameter_sample_count
            out.append(candidate)
            fill_counts[strategy_type] = slot_index
            return True

        for pass_index in range(2):
            for preferred_rank, strategy_type in enumerate(preferred_types, 1):
                if len(out) >= fill_budget:
                    break
                if pass_index == 0 and int(current_counts.get(strategy_type) or 0) > 0:
                    continue
                maybe_add(strategy_type, preferred_rank)
            if len(out) >= fill_budget:
                break

        return out[:fill_budget]

    def _quota_fill_source_mode(
        self,
        strategy_type: str,
        *,
        snapshot: Optional[dict] = None,
        current_candidates: Optional[list[dict]] = None,
        parameter_source: str,
        parameter_sample_count: int,
    ) -> str:
        if parameter_source == "historical_distribution" and parameter_sample_count >= 3:
            return "historical_guided"
        if current_candidates:
            return "signal_aligned"
        return "no_signal_fallback"

    @staticmethod
    def _quota_fill_quality_tier(fill_source_mode: str) -> str:
        if fill_source_mode == "historical_guided":
            return "oos_validated_history"
        if fill_source_mode == "signal_aligned":
            return "market_signal_aligned"
        return "fallback_only"
