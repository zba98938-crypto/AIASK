"""Factor evidence and degraded-stage fallback for a single run."""

from __future__ import annotations

import logging
import os
from typing import Any, Awaitable, Callable

from ..run_models import StageStatus
from ..services.cycle_artifacts import compact_factor_research_snapshot, with_stage_meta
from .state import CycleState

logger = logging.getLogger(__name__)


def factor_refresh_snapshot(snapshot: dict[str, Any], *, read_only: bool) -> dict[str, Any]:
    requested = str(os.getenv("STRATEGY_FACTORY_FACTOR_REFRESH_SELF_HEAL", "0") or "0").strip().lower()
    return {**snapshot, "_factor_refresh_self_heal": not read_only and requested in {"1", "true", "yes", "on"}}


def _factor_stage(snapshot: dict[str, Any], trace_id: str) -> dict[str, Any]:
    factor_summary = dict((snapshot.get("factor_research") or {}).get("summary") or {})
    compact_factor_research = compact_factor_research_snapshot(snapshot.get("factor_research"))
    return with_stage_meta(
        "factor_research",
        trace_id,
        {
            "active_factor_count": int(factor_summary.get("active_factor_count") or 0),
            "active_candidate_count": int(factor_summary.get("active_candidate_count") or 0),
            "active_family_count": len(list(factor_summary.get("active_family_names") or [])),
            "active_regime_count": len(list(factor_summary.get("active_regime_names") or [])),
            "ranked_factor_count": int(factor_summary.get("ranked_factor_count") or 0),
            "top_factor_names": list(factor_summary.get("top_factor_names") or []),
            "top_candidate_names": list(factor_summary.get("top_candidate_names") or []),
            "active_family_names": list(factor_summary.get("active_family_names") or []),
            "active_regime_names": list(factor_summary.get("active_regime_names") or []),
            "preferred_strategy_types": list(factor_summary.get("preferred_strategy_types") or []),
            "family_preference_order": list(factor_summary.get("family_preference_order") or []),
            "family_preference_source_mode": factor_summary.get("family_preference_source_mode"),
            "factor_source_mode": factor_summary.get("factor_source_mode"),
            "governed_candidate_pool_mode": factor_summary.get("governed_candidate_pool_mode"),
            "governed_candidate_pool_provisional": bool(
                factor_summary.get("governed_candidate_pool_provisional")
            ),
            "governed_pending_ratio": factor_summary.get("governed_pending_ratio"),
            "governed_pending_candidate_count": int(
                factor_summary.get("governed_pending_candidate_count") or 0
            ),
            "governed_ineligible_candidate_count": int(
                factor_summary.get("governed_ineligible_candidate_count") or 0
            ),
            "governed_candidate_pool_provisional_spillover_count": int(
                factor_summary.get("governed_candidate_pool_provisional_spillover_count") or 0
            ),
            "governed_candidate_pool_provisional_spillover_policy_status": (
                factor_summary.get("governed_candidate_pool_provisional_spillover_policy_status")
            ),
            "governed_candidate_pool_provisional_pending_count": int(
                factor_summary.get("governed_candidate_pool_provisional_pending_count") or 0
            ),
            "governed_candidate_pool_strict_shortfall_count": int(
                factor_summary.get("governed_candidate_pool_strict_shortfall_count") or 0
            ),
            "degraded": bool((snapshot.get("factor_research") or {}).get("degraded")),
            "freshness_days": factor_summary.get("freshness_days"),
            "governed_freshness_days": factor_summary.get("governed_freshness_days"),
            "governed_blocked_ratio": factor_summary.get("governed_blocked_ratio"),
            "governed_latest_candidate_at": factor_summary.get("governed_latest_candidate_at"),
            "latest_factor_date": factor_summary.get("latest_factor_date"),
            "scheduler_recent_success": bool(factor_summary.get("scheduler_recent_success")),
            "scheduler_llm_validation_status": factor_summary.get("scheduler_llm_validation_status"),
            "stock_family_allocation_count": int(factor_summary.get("stock_family_allocation_count") or 0),
            "stock_family_allocation_entropy": factor_summary.get("stock_family_allocation_entropy"),
            "stock_family_allocation_source_mode": factor_summary.get("stock_family_allocation_source_mode"),
            "quality_flags": list(factor_summary.get("quality_flags") or []),
            "governed_blocking_reason_counts": dict(
                factor_summary.get("governed_blocking_reason_counts") or {}
            ),
            "governed_pending_reason_counts": dict(
                factor_summary.get("governed_pending_reason_counts") or {}
            ),
            "governed_ineligible_reason_counts": dict(
                factor_summary.get("governed_ineligible_reason_counts") or {}
            ),
            "governed_candidate_pool_provisional_spillover_policy": dict(
                factor_summary.get("governed_candidate_pool_provisional_spillover_policy") or {}
            ),
            "refresh_attempted": bool(factor_summary.get("refresh_attempted")),
            "refresh_status": factor_summary.get("refresh_status"),
            "refresh_trigger": factor_summary.get("refresh_trigger"),
            "refresh_error": factor_summary.get("refresh_error"),
            "active_candidate_pool": compact_factor_research.get("active_candidate_pool") or {},
            "source_chain": list((snapshot.get("factor_research") or {}).get("source_chain") or []),
        },
        status=(
            StageStatus.PARTIAL
            if bool((snapshot.get("factor_research") or {}).get("degraded"))
            or bool(factor_summary.get("stale"))
            or (
                bool(factor_summary.get("refresh_attempted"))
                and str(factor_summary.get("refresh_status") or "").strip().lower()
                not in {"success", "not_needed", "disabled"}
            )
            else StageStatus.COMPLETED
        ),
    )


def _factor_failure(state: CycleState, exc: Exception) -> None:
    snapshot = state.snapshot
    trace_id = state.context.trace_id
    results = state.results
    logger.warning("StrategyFactory: factor research stage failed: %s", exc)
    snapshot["factor_research"] = {
        "active_factors": [],
        "ranked_factors": [],
        "positive_rising_factors": [],
        "preferred_strategy_types": [],
        "governed_candidates": [],
        "active_candidate_pool": {},
        "active_family_summary": [],
        "active_regime_summary": [],
        "research_rationale": [str(exc)],
        "source_chain": ["factor_research_error"],
        "degraded": True,
        "summary": {
            "active_factor_count": 0,
            "active_candidate_count": 0,
            "ranked_factor_count": 0,
            "top_factor_names": [],
            "top_candidate_names": [],
            "active_family_names": [],
            "active_regime_names": [],
            "preferred_strategy_types": [],
            "factor_source_mode": "error_fallback",
            "governed_blocked_ratio": 0.0,
            "governed_freshness_days": None,
            "governed_latest_candidate_at": None,
            "scheduler_recent_success": False,
            "scheduler_llm_validation_status": None,
            "degraded": True,
            "quality_flags": ["failed"],
        },
    }
    results["stages"]["factor_research"] = with_stage_meta(
        "factor_research",
        trace_id,
        {
            "active_factor_count": 0,
            "active_candidate_count": 0,
            "active_family_count": 0,
            "active_regime_count": 0,
            "ranked_factor_count": 0,
            "top_factor_names": [],
            "top_candidate_names": [],
            "active_family_names": [],
            "active_regime_names": [],
            "preferred_strategy_types": [],
            "factor_source_mode": "error_fallback",
            "governed_blocked_ratio": 0.0,
            "governed_freshness_days": None,
            "governed_latest_candidate_at": None,
            "scheduler_recent_success": False,
            "scheduler_llm_validation_status": None,
            "degraded": True,
            "quality_flags": ["failed"],
            "error": str(exc),
        },
        status=StageStatus.FAILED,
        ok=False,
        hard_failure=True,
        degraded=True,
    )


async def run_factor_research(
    state: CycleState,
    gateway: Any,
    build_artifact: Callable[[Any, Any, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> None:
    snapshot = state.snapshot
    results = state.results
    try:
        refresh = factor_refresh_snapshot(snapshot, read_only=state.context.read_only)
        artifact = await build_artifact(gateway, state.context.db, refresh)
        snapshot["factor_research"] = dict(artifact or {})
        results["stages"]["factor_research"] = _factor_stage(snapshot, state.context.trace_id)
    except Exception as exc:
        _factor_failure(state, exc)

    results["snapshot_summary"] = {
        **dict(results.get("snapshot_summary") or {}),
        "factor_research": compact_factor_research_snapshot(snapshot.get("factor_research")),
    }


def attach_research_artifact(results: dict[str, Any], research_plane: dict[str, Any]) -> None:
    if "factor_research" in results.get("stages", {}):
        results["stages"]["factor_research"]["research_plane_contract_version"] = (
            research_plane.get("contract_version")
        )
        results["stages"]["factor_research"]["research_artifact"] = dict(
            research_plane.get("research_artifact") or {}
        )
