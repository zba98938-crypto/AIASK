"""Strategy family preferences, exposure and feedback limits."""

from __future__ import annotations

from typing import Dict, List, Optional

from .. import constants
from .candidates import CandidateFields


class StrategyProfiles(CandidateFields):
    _TREND_CLUSTER_TYPES = frozenset({"momentum", "ma_cross", "volatility_breakout", "event_structure_breakout", "sector_rotation"})
    _LOCAL_GENERATION_CAPS = {
        "mean_reversion_short": 1,
    }
    _DIVERSIFICATION_GROUPS = {
        "quality_defensive": frozenset({"quality_factor", "value_factor", "macro_timing"}),
        "mean_reversion": frozenset({"rsi", "gap_fill", "mean_reversion_short"}),
        "flow_rotation": frozenset({"north_capital_track", "sector_rotation", "margin_divergence"}),
        "event_breakout": frozenset({"event_structure_breakout", "volatility_breakout", "momentum"}),
    }
    _POOL_PROFILE_BY_TYPE = {
        "momentum": "high_vol_growth",
        "volatility_breakout": "high_vol_growth",
        "event_structure_breakout": "high_vol_growth",
        "growth_factor": "high_vol_growth",
        "gap_fill": "high_vol_growth",
        "mean_reversion_short": "high_vol_growth",
        "rsi": "high_vol_growth",
        "quality_factor": "low_vol_defensive",
        "value_factor": "low_vol_defensive",
        "macro_timing": "low_vol_defensive",
        "north_capital_track": "cycle_resource",
        "sector_rotation": "cycle_resource",
        "margin_divergence": "cycle_resource",
        "ma_cross": "cycle_resource",
    }

    @classmethod
    def _trend_cluster_count(cls, candidates: Optional[List[dict]]) -> int:
        return sum(
            1
            for item in list(candidates or [])
            if str((item or {}).get("strategy_type") or "").strip() in cls._TREND_CLUSTER_TYPES
        )

    @classmethod
    def _diversification_debt(cls, candidates: Optional[List[dict]]) -> List[str]:
        present = {
            str((item or {}).get("strategy_type") or "").strip()
            for item in list(candidates or [])
            if str((item or {}).get("strategy_type") or "").strip()
        }
        debt: List[str] = []
        for group_name, members in cls._DIVERSIFICATION_GROUPS.items():
            if not any(strategy_type in present for strategy_type in members):
                debt.append(group_name)
        return debt

    @classmethod
    def _pool_profile_distribution(cls, candidates: Optional[List[dict]]) -> Dict[str, int]:
        distribution: Dict[str, int] = {}
        for item in list(candidates or []):
            strategy_type = str((item or {}).get("strategy_type") or "").strip()
            profile = cls._POOL_PROFILE_BY_TYPE.get(strategy_type, "unknown")
            distribution[profile] = distribution.get(profile, 0) + 1
        return distribution

    @classmethod
    def _local_generation_cap(cls, strategy_type: str) -> Optional[int]:
        normalized = str(strategy_type or "").strip().lower()
        if not normalized:
            return None
        cap = cls._LOCAL_GENERATION_CAPS.get(normalized)
        return int(cap) if cap is not None else None

    @classmethod
    def _factor_maps(cls, snapshot: dict) -> tuple[Dict[str, float], Dict[str, str]]:
        artifact = cls._factor_research(snapshot)
        ranked_factors = list(artifact.get("ranked_factors") or [])
        factor_ic: Dict[str, float] = {}
        factor_trend: Dict[str, str] = {}
        for item in ranked_factors:
            name = str((item or {}).get("factor_name") or "").strip()
            if not name:
                continue
            factor_ic[name] = cls._safe_float((item or {}).get("ic_value"))
            factor_trend[name] = str((item or {}).get("trend") or "flat").strip().lower() or "flat"
        if factor_ic or factor_trend:
            return factor_ic, factor_trend
        active_candidate_pool = dict(artifact.get("active_candidate_pool") or {})
        top_candidates = list(active_candidate_pool.get("top_candidates") or [])
        for item in top_candidates:
            family = str((item or {}).get("family") or "").strip().lower()
            if not family:
                continue
            factor_ic[family] = max(
                factor_ic.get(family, 0.0),
                cls._safe_float((item or {}).get("total_score")) / 100.0,
            )
            factor_trend[family] = "rising"
        if factor_ic or factor_trend:
            return factor_ic, factor_trend
        return dict(snapshot.get("factor_ic") or {}), dict(snapshot.get("factor_ic_trend") or {})

    @classmethod
    def _strong_rising_factor_names(cls, snapshot: dict, minimum_ic: float = 0.04) -> List[str]:
        factor_ic, factor_trend = cls._factor_maps(snapshot)
        return [
            name
            for name, ic_value in factor_ic.items()
            if cls._safe_float(ic_value) >= minimum_ic and str(factor_trend.get(name) or "").strip().lower() == "rising"
        ]

    @classmethod
    def _factor_preferred_strategy_types(cls, snapshot: dict) -> List[str]:
        artifact = cls._factor_research(snapshot)
        preferred = [
            str(item).strip()
            for item in list(artifact.get("preferred_strategy_types") or [])
            if str(item).strip() in constants.CATEGORY_MINIMUMS
        ]
        if preferred:
            return preferred

        factor_ic, factor_trend = cls._factor_maps(snapshot)
        derived: List[str] = []
        for factor_name in ("momentum", "value", "quality", "growth"):
            trend = str(factor_trend.get(factor_name) or "").strip().lower()
            ic_value = cls._safe_float(factor_ic.get(factor_name))
            if trend == "rising" and ic_value > 0.0:
                mapped = tuple(constants.preferred_strategy_types_for_factor(factor_name, default=[]))
                for strategy_type in mapped:
                    if strategy_type in constants.CATEGORY_MINIMUMS and strategy_type not in derived:
                        derived.append(strategy_type)
        return derived

    @staticmethod
    def _family_negative_feedback_factor(strategy_type: str, snapshot: dict) -> float:
        family_feedback = dict((snapshot or {}).get("family_gate_feedback") or {})
        normalized_type = str(strategy_type or "").strip().lower()
        if not normalized_type:
            return 1.0
        entry = dict(
            family_feedback.get(normalized_type)
            or family_feedback.get(str(strategy_type or "").strip())
            or {}
        )
        if not entry:
            return 1.0
        try:
            ema = float(entry.get("ema_submit_count") or 0.0)
        except (TypeError, ValueError):
            ema = 1.0
        try:
            raw_failure_rate = entry.get("gate_failure_rate")
            if raw_failure_rate is None:
                raw_failure_rate = entry.get("submission_gate_failure_rate")
            gate_failure_rate = float(raw_failure_rate or 0.0)
        except (TypeError, ValueError):
            gate_failure_rate = 0.0
        if bool(entry.get("freeze_active")):
            return 0.0
        if bool(entry.get("suppressed")) or bool(entry.get("suppress_active")):
            return 0.15
        if bool(entry.get("cooldown_active")) or gate_failure_rate >= 0.95:
            return 0.25
        if gate_failure_rate >= 0.75:
            return 0.5
        if ema >= 1.0:
            return 1.0
        if ema >= 0.3:
            return 0.6
        return 0.25
