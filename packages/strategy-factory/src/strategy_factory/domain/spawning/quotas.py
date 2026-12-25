"""Allocate remaining generation slots under family, feedback and trend limits."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional

from .. import constants
from ..parameter_distribution_registry import ParameterDistributionRegistry
from ..targets import _normalize_target_codes
from .anchors import EventAnchors
from .budgets import SignalBudgets


@dataclass(slots=True)
class _Allocation:
    snapshot: dict
    current_candidates: List[dict]
    current_counts: dict[str, int]
    budget: int
    registry: ParameterDistributionRegistry
    fills: List[dict] = field(default_factory=list)
    fill_counts: dict[str, int] = field(default_factory=dict)


class QuotaFill(EventAnchors, SignalBudgets):
    @classmethod
    def _coverage_fill_priority(cls, current_candidates: Optional[List[dict]]) -> List[str]:
        debt = cls._diversification_debt(current_candidates)
        preferred: List[str] = []

        def add(*types: str) -> None:
            for strategy_type in types:
                if strategy_type in constants.CATEGORY_MINIMUMS and strategy_type not in preferred:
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
        allocation = _Allocation(snapshot, current_candidates, current_counts, fill_budget, parameter_registry)
        # First address missing families, then consider remaining slots.
        for pass_index in range(2):
            for preferred_rank, strategy_type in enumerate(preferred_types, 1):
                if len(allocation.fills) >= fill_budget:
                    break
                if pass_index == 0 and int(current_counts.get(strategy_type) or 0) > 0:
                    continue
                self._try_fill(allocation, strategy_type, preferred_rank)
            if len(allocation.fills) >= fill_budget:
                break

        return allocation.fills[:fill_budget]

    def _trend_limit_reached(self, allocation: _Allocation, strategy_type: str) -> bool:
        current_candidates = allocation.current_candidates
        out = allocation.fills
        existing_total = len(current_candidates) + len(out)
        existing_trend = self._trend_cluster_count(current_candidates) + self._trend_cluster_count(out)
        if strategy_type in self._TREND_CLUSTER_TYPES and existing_total > 0 and existing_trend / existing_total >= 0.5:
            return True
        projected_total = len(current_candidates) + len(out) + 1
        projected_trend = (
            self._trend_cluster_count(current_candidates)
            + self._trend_cluster_count(out)
            + (1 if strategy_type in self._TREND_CLUSTER_TYPES else 0)
        )
        if (
            strategy_type in self._TREND_CLUSTER_TYPES
            and projected_total > 0
            and projected_trend / projected_total > 0.5
        ):
            return True
        return False

    def _try_fill(self, allocation: _Allocation, strategy_type: str, preferred_rank: int) -> None:
        snapshot = allocation.snapshot
        current_counts = allocation.current_counts
        fill_counts = allocation.fill_counts
        if strategy_type == "momentum":
            return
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
                return
            if not event_prefilter.get("passed"):
                return
        current = int(current_counts.get(strategy_type) or 0) + int(fill_counts.get(strategy_type) or 0)
        desired_generated_count = 1 if preferred_rank > 2 else 2
        original_desired_generated_count = desired_generated_count
        feedback_factor = self._family_negative_feedback_factor(strategy_type, snapshot)
        if feedback_factor <= 0:
            return
        desired_generated_count = max(0, int(round(desired_generated_count * feedback_factor)))
        if desired_generated_count <= 0:
            return
        generation_cap = self._local_generation_cap(strategy_type)
        if generation_cap is not None:
            desired_generated_count = min(desired_generated_count, generation_cap)
            if current >= generation_cap:
                return
        if current >= desired_generated_count:
            return
        if self._trend_limit_reached(allocation, strategy_type):
            return
        slot_index = int(fill_counts.get(strategy_type) or 0) + 1
        params, parameter_source, parameter_sample_count = self._resolved_varied_defaults(
            strategy_type,
            slot_index - 1,
            snapshot=snapshot,
            registry=allocation.registry,
        )
        fill_source_mode = self._quota_fill_source_mode(
            strategy_type,
            snapshot=snapshot,
            current_candidates=allocation.current_candidates,
            parameter_source=parameter_source,
            parameter_sample_count=parameter_sample_count,
        )
        fill_quality_tier = self._quota_fill_quality_tier(fill_source_mode)
        quota_fill = {
            "strategy_type": strategy_type,
            "current_count": int(current_counts.get(strategy_type) or 0),
            "minimum_required": constants.CATEGORY_MINIMUMS.get(strategy_type, 0),
            "desired_generated_count": desired_generated_count,
            "original_desired_generated_count": original_desired_generated_count,
            "feedback_factor": feedback_factor,
            "feedback_limited": feedback_factor < 1.0,
            "fill_budget": allocation.budget,
            "preferred_rank": preferred_rank,
            "slot_index": slot_index,
            "parameter_source": parameter_source,
            "parameter_sample_count": parameter_sample_count,
            "fill_source_mode": fill_source_mode,
            "fill_quality_tier": fill_quality_tier,
        }
        extras = None
        if strategy_type == "event_structure_breakout":
            extras = self._anchored_fill_fields(event_prefilter, event_anchor)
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
        allocation.fills.append(candidate)
        fill_counts[strategy_type] = slot_index

    def _anchored_fill_fields(self, event_prefilter: dict, event_anchor: dict) -> dict:
        return self._high_precision_candidate_fields(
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
