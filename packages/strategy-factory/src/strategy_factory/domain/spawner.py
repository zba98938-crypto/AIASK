"""策略工厂候选生成。"""

from __future__ import annotations

from typing import Dict, List

from .market_evidence import apply_evidence_first_candidate
from .spawn_policy_registry import get_spawn_policy_version
from .spawning.events import EventSignals
from .spawning.factors import FactorSignals
from .spawning.market import MarketSignals
from .spawning.quotas import QuotaFill
from .spawning.report import SpawnReporting
from .spawning.targets import SnapshotTargets


class StrategySpawner(EventSignals, FactorSignals, MarketSignals, QuotaFill, SnapshotTargets, SpawnReporting):
    """根据每日数据快照生成候选策略。"""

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
