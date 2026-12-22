"""Identify the governed factor pool consistently in reports and readiness decisions."""
from typing import Any


def resolve_governed_pool_state(factor_summary: dict[str, Any] | None = None) -> dict[str, Any]:
    summary = dict(factor_summary or {})
    factor_source_mode = str(summary.get("factor_source_mode") or "").strip().lower()
    active_candidate_count = int(summary.get("active_candidate_count") or 0)
    governed_source_candidate_count = int(summary.get("governed_source_candidate_count") or 0)
    governed_candidate_pool_mode = (
        str(
            summary.get("governed_candidate_pool_mode")
            or summary.get("active_pool_mode")
            or ""
        ).strip().lower()
        or None
    )
    governed_candidate_pool_provisional = bool(
        summary.get("governed_candidate_pool_provisional")
    ) or governed_candidate_pool_mode == "provisional_validated_watch"
    governed_candidate_pool_active = bool(
        active_candidate_count > 0
        and (
            factor_source_mode == "governed_candidate_pool"
            or factor_source_mode == "active_factor_pool_fallback"
            or governed_source_candidate_count > 0
            or governed_candidate_pool_mode in {
                "strict_governed",
                "provisional_validated_watch",
                "active_factor_pool_fallback",
            }
        )
    )
    return {
        "mode": governed_candidate_pool_mode,
        "active": governed_candidate_pool_active,
        "provisional": governed_candidate_pool_provisional,
    }
