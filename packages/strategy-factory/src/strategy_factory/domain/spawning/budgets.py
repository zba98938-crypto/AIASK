"""Apply source caps and family feedback before allocating signal variants."""

from __future__ import annotations

import json
from typing import Dict, List, Optional

from .. import constants
from ..parameter_distribution_registry import ParameterDistributionRegistry
from ..spawn_policy_registry import get_event_ready_source_weights
from .parameters import ParameterSampling
from .profiles import StrategyProfiles


class SignalBudgets(StrategyProfiles, ParameterSampling):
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
        return max(
            0,
            constants.SPAWNER_EVENT_SOURCE_BASE_CAP
            + (constants.SPAWNER_EVENT_SOURCE_SUPPLEMENTAL_BONUS if event_ready_supplemental else 0),
        )

    @staticmethod
    def _event_ready_source_weights(*, event_ready_supplemental: bool) -> Dict[str, float]:
        return get_event_ready_source_weights(event_ready_supplemental=event_ready_supplemental)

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

    @classmethod
    def _event_ready_supports_local_fill(cls, snapshot: dict) -> bool:
        strong_factor_count = len(cls._strong_rising_factor_names(snapshot, minimum_ic=0.04))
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
                if strategy_type in constants.CATEGORY_MINIMUMS and strategy_type not in preferred:
                    preferred.append(strategy_type)

        fear_greed = int(snapshot.get("fear_greed_index") or 50)
        if fear_greed <= 35:
            add("rsi", "gap_fill", "mean_reversion_short", "quality_factor", "macro_timing")
        elif fear_greed >= 65:
            add(
                "event_structure_breakout",
                "growth_factor",
                "quality_factor",
                "north_capital_track",
                "sector_rotation",
                "volatility_breakout",
            )
        else:
            add(
                "event_structure_breakout",
                "quality_factor",
                "north_capital_track",
                "sector_rotation",
                "gap_fill",
                "ma_cross",
            )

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
        return sorted(
            preferred, key=lambda strategy_type: (int(counts.get(strategy_type) or 0), preferred.index(strategy_type))
        )

    @classmethod
    def _quota_fill_budget(cls, snapshot: dict, signal_candidate_count: int) -> int:
        completeness = dict(snapshot.get("completeness") or {})
        completion_ratio = float(completeness.get("completion_ratio") or 1.0)
        event_ready = cls._event_research_ready(snapshot)
        has_historical_distribution = ParameterDistributionRegistry.from_snapshot(snapshot).has_any_distribution()
        target_total = constants.SPAWNER_TARGET_TOTAL
        if completion_ratio < 1.0:
            target_total = min(target_total, max(4, int(round(constants.SPAWNER_TARGET_TOTAL * 0.75))))
        budget = max(0, target_total - max(0, int(signal_candidate_count or 0)))
        if event_ready:
            if signal_candidate_count <= 0 or not cls._event_ready_supports_local_fill(snapshot):
                return 0
            return min(budget, constants.SPAWNER_EVENT_FILL_BUDGET_MAX)
        if signal_candidate_count <= 0 and not has_historical_distribution:
            return min(budget, 1)
        return min(budget, constants.SPAWNER_FILL_BUDGET_MAX)

    @classmethod
    def _signal_expansion_budget(cls, snapshot: dict, signal_candidate_count: int) -> int:
        if signal_candidate_count <= 0:
            return 0
        remaining = max(0, constants.SPAWNER_TARGET_TOTAL - max(0, int(signal_candidate_count or 0)))
        if remaining <= 0:
            return 0
        strong_factor_count = len(cls._strong_rising_factor_names(snapshot, minimum_ic=0.04))
        extreme_fg = abs(float(snapshot.get("fear_greed_index") or 50.0) - 50.0) >= 18.0
        north_3d = abs(float(snapshot.get("north_fund_3d_net") or 0.0)) >= 5_000_000_000
        margin_5d = abs(float(snapshot.get("margin_5d_change_pct") or 0.0)) >= 2.0
        signal_strength = strong_factor_count + int(extreme_fg) + int(north_3d) + int(margin_5d)
        if signal_strength <= 0:
            return 0
        return min(remaining, constants.SPAWNER_FILL_BUDGET_MAX, max(1, signal_strength + 1))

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
            threshold_hits[strategy_type] = threshold_hits.get(strategy_type, 0) + len(
                item.get("trigger_thresholds") or []
            )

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
            existing_total_for_type = int(current_counts.get(strategy_type) or 0) + int(
                variation_counts.get(strategy_type) or 0
            )
            if generation_cap is not None and existing_total_for_type >= generation_cap:
                continue
            desired_variants = min(
                3,
                max(
                    1,
                    int(current_counts.get(strategy_type) or 0)
                    - 1
                    + (1 if int(threshold_hits.get(strategy_type) or 0) >= 3 else 0),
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
