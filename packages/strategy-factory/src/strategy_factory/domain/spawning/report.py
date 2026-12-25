"""Generation audit and effective quota coverage."""

from __future__ import annotations

from typing import Dict, List, Optional

from ..market_evidence import summarize_generation_quality
from ..spawn_policy_registry import get_spawn_policy_version
from .profiles import StrategyProfiles


class SpawnReporting(StrategyProfiles):
    @classmethod
    def _build_spawn_report(
        cls,
        candidates: List[dict],
        *,
        event_ready: bool = False,
        event_ready_supplemental: bool = False,
        source_raw_counts: Optional[Dict[str, int]] = None,
        source_budget_caps: Optional[Dict[str, Optional[int]]] = None,
        source_budget_weights: Optional[Dict[str, Optional[float]]] = None,
        signal_feedback_summary: Optional[dict] = None,
    ) -> dict:
        source_counts: Dict[str, int] = {}
        strategy_type_counts: Dict[str, int] = {}
        quota_fill_count = 0
        signal_trigger_count = 0
        threshold_hit_count = 0
        parameter_source_counts: Dict[str, int] = {}
        quota_fill_mode_counts: Dict[str, int] = {}
        quota_fill_quality_counts: Dict[str, int] = {}
        quota_fill_feedback_limited_count = 0
        quota_fill_feedback_limited_type_counts: Dict[str, int] = {}
        historical_quota_fill_count = 0
        signal_aligned_quota_fill_count = 0
        no_signal_quota_fill_count = 0
        for candidate in candidates:
            generation_reason = candidate.get("generation_reason") or {}
            source = str(generation_reason.get("source") or "unknown")
            strategy_type = str(candidate.get("strategy_type") or "unknown")
            parameter_source = str(candidate.get("parameter_source") or "").strip()
            source_counts[source] = source_counts.get(source, 0) + 1
            strategy_type_counts[strategy_type] = strategy_type_counts.get(strategy_type, 0) + 1
            if parameter_source:
                parameter_source_counts[parameter_source] = parameter_source_counts.get(parameter_source, 0) + 1
            threshold_hit_count += len(candidate.get("trigger_thresholds") or [])
            if candidate.get("quota_fill"):
                quota_fill_count += 1
                fill_meta = dict(candidate.get("quota_fill") or {})
                fill_mode = str(fill_meta.get("fill_source_mode") or "unknown").strip()
                fill_quality = str(fill_meta.get("fill_quality_tier") or "unknown").strip()
                if bool(fill_meta.get("feedback_limited")):
                    quota_fill_feedback_limited_count += 1
                    quota_fill_feedback_limited_type_counts[strategy_type] = (
                        quota_fill_feedback_limited_type_counts.get(strategy_type, 0) + 1
                    )
                if fill_mode:
                    quota_fill_mode_counts[fill_mode] = quota_fill_mode_counts.get(fill_mode, 0) + 1
                if fill_quality:
                    quota_fill_quality_counts[fill_quality] = quota_fill_quality_counts.get(fill_quality, 0) + 1
                if fill_mode == "historical_guided":
                    historical_quota_fill_count += 1
                elif fill_mode == "signal_aligned":
                    signal_aligned_quota_fill_count += 1
                elif fill_mode == "no_signal_fallback":
                    no_signal_quota_fill_count += 1
            else:
                signal_trigger_count += 1
        raw_counts = dict(source_raw_counts or {})
        budget_caps = dict(source_budget_caps or {})
        budget_weights = dict(source_budget_weights or {})
        signal_feedback = dict(signal_feedback_summary or {})
        trimmed_count = sum(
            max(0, int(raw_counts.get(source, 0) or 0) - int(source_counts.get(source, 0) or 0))
            for source in raw_counts
        )
        trend_cluster_count = cls._trend_cluster_count(candidates)
        diversification_debt = cls._diversification_debt(candidates)
        generation_quality = summarize_generation_quality(candidates)
        return {
            "summary": {
                "policy_version": get_spawn_policy_version(),
                "candidate_count": len(candidates),
                "source_counts": source_counts,
                "strategy_type_counts": strategy_type_counts,
                "quota_fill_count": quota_fill_count,
                "signal_trigger_count": signal_trigger_count,
                "threshold_hit_count": threshold_hit_count,
                "event_ready": bool(event_ready),
                "event_ready_supplemental": bool(event_ready_supplemental),
                "source_raw_counts": raw_counts,
                "source_budget_caps": budget_caps,
                "source_budget_weights": budget_weights,
                "source_trimmed_count": trimmed_count,
                "signal_feedback_limited_count": int(signal_feedback.get("signal_feedback_limited_count") or 0),
                "signal_feedback_limited_type_counts": dict(
                    signal_feedback.get("signal_feedback_limited_type_counts") or {}
                ),
                "signal_feedback_factor_by_type": dict(
                    signal_feedback.get("signal_feedback_factor_by_type") or {}
                ),
                "parameter_source_counts": parameter_source_counts,
                "historical_distribution_count": int(parameter_source_counts.get("historical_distribution") or 0),
                "quota_fill_mode_counts": quota_fill_mode_counts,
                "quota_fill_quality_counts": quota_fill_quality_counts,
                "quota_fill_feedback_limited_count": quota_fill_feedback_limited_count,
                "quota_fill_feedback_limited_type_counts": quota_fill_feedback_limited_type_counts,
                "historical_guided_quota_fill_count": historical_quota_fill_count,
                "signal_aligned_quota_fill_count": signal_aligned_quota_fill_count,
                "no_signal_quota_fill_count": no_signal_quota_fill_count,
                "effective_quota_fill_count": max(quota_fill_count - no_signal_quota_fill_count, 0),
                "trend_cluster_ratio": round(trend_cluster_count / len(candidates), 4) if candidates else 0.0,
                "diversification_debt": diversification_debt,
                "pool_profile_distribution": cls._pool_profile_distribution(candidates),
                "direction_counts": dict(generation_quality.get("direction_counts") or {}),
                "confidence_distribution": dict(generation_quality.get("confidence_distribution") or {}),
                "evidence_source_counts": dict(generation_quality.get("evidence_source_counts") or {}),
                "template_dominance_count": int(generation_quality.get("template_dominance_count") or 0),
                "factor_backed_candidate_count": int(generation_quality.get("factor_backed_candidate_count") or 0),
                "event_backed_candidate_count": int(generation_quality.get("event_backed_candidate_count") or 0),
                "non_proxy_evidence_ratio_mean": generation_quality.get("non_proxy_evidence_ratio_mean"),
                "generation_quality_flags": list(generation_quality.get("generation_quality_flags") or []),
            }
        }
