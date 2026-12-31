"""Build cycle metadata, condensed research snapshots and persistence diagnostics."""

from __future__ import annotations

import logging
from typing import Any, Optional

from ..cycle.production import product_reason
from ..run_models import FactoryRunStatus, StageStatus, build_stage_result, resolve_run_status, summarize_stage_results

logger = logging.getLogger(__name__)


def _compact_active_candidate_pool(
    factor_research: Optional[dict[str, Any]],
    *,
    candidate_limit: int = 5,
    summary_limit: int = 5,
) -> dict[str, Any]:
    artifact = dict(factor_research or {})
    active_pool = dict(artifact.get("active_candidate_pool") or {})

    def _normalize_list(value: Any) -> list[str]:
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip() for item in value if str(item).strip()]
        token = str(value or "").strip()
        return [token] if token else []

    def _normalize_risk_audit(value: Any) -> dict[str, Any]:
        payload = dict(value or {}) if isinstance(value, dict) else {}
        return {
            "lookahead_risk_level": str(payload.get("lookahead_risk_level") or "").strip() or None,
            "multiple_testing_risk_level": str(payload.get("multiple_testing_risk_level") or "").strip() or None,
            "overall_risk_level": str(payload.get("overall_risk_level") or "").strip() or None,
            "lookahead_available": bool(payload.get("lookahead_available")),
            "multiple_testing_available": bool(payload.get("multiple_testing_available")),
            "required_audits_complete": bool(payload.get("required_audits_complete")),
            "blocked": bool(payload.get("blocked")),
            "block_reasons": _normalize_list(payload.get("block_reasons")),
        }

    def _normalize_lineage(value: Any) -> dict[str, Any]:
        payload = dict(value or {}) if isinstance(value, dict) else {}
        return {
            "generation_artifact_id": str(payload.get("generation_artifact_id") or "").strip() or None,
            "validation_artifact_id": str(payload.get("validation_artifact_id") or "").strip() or None,
            "memory_record_id": str(payload.get("memory_record_id") or "").strip() or None,
            "resolved_from": str(payload.get("resolved_from") or "").strip() or None,
            "candidate_index": payload.get("candidate_index"),
        }

    top_candidates: list[dict[str, Any]] = []
    for item in list(active_pool.get("top_candidates") or [])[: max(1, int(candidate_limit or 5))]:
        if not isinstance(item, dict):
            continue
        top_candidates.append(
            {
                "artifact_id": str(item.get("artifact_id") or "").strip() or None,
                "name": str(item.get("name") or "").strip() or None,
                "family": str(item.get("family") or "").strip() or None,
                "expected_regime": _normalize_list(item.get("expected_regime")),
                "expected_holding_period": item.get("expected_holding_period"),
                "grade": str(item.get("grade") or "").strip() or None,
                "recommendation": str(item.get("recommendation") or "").strip() or None,
                "registry_stage": str(item.get("registry_stage") or "").strip() or None,
                "pool_entry_mode": str(item.get("pool_entry_mode") or "").strip() or None,
                "total_score": item.get("total_score"),
                "admission_blocked": bool(item.get("admission_blocked")),
                "admission_block_reasons": _normalize_list(item.get("admission_block_reasons")),
                "source_generation_artifact_id": str(item.get("source_generation_artifact_id") or "").strip() or None,
                "source_validation_artifact_id": str(item.get("source_validation_artifact_id") or "").strip() or None,
                "memory_record_id": str(item.get("memory_record_id") or "").strip() or None,
                "latest_validation_at": item.get("latest_validation_at"),
                "latest_validation_age_days": item.get("latest_validation_age_days"),
                "lineage": _normalize_lineage(item.get("lineage")),
                "risk_audit": _normalize_risk_audit(item.get("risk_audit")),
            }
        )

    excluded_candidates: list[dict[str, Any]] = []
    for item in list(active_pool.get("excluded_candidates") or [])[: max(1, int(candidate_limit or 5))]:
        if not isinstance(item, dict):
            continue
        excluded_candidates.append(
            {
                "artifact_id": str(item.get("artifact_id") or "").strip() or None,
                "name": str(item.get("name") or "").strip() or None,
                "family": str(item.get("family") or "").strip() or None,
                "expected_regime": _normalize_list(item.get("expected_regime")),
                "expected_holding_period": item.get("expected_holding_period"),
                "grade": str(item.get("grade") or "").strip() or None,
                "recommendation": str(item.get("recommendation") or "").strip() or None,
                "registry_stage": str(item.get("registry_stage") or "").strip() or None,
                "total_score": item.get("total_score"),
                "admission_blocked": bool(item.get("admission_blocked")),
                "admission_block_reasons": _normalize_list(item.get("admission_block_reasons")),
                "source_generation_artifact_id": str(item.get("source_generation_artifact_id") or "").strip() or None,
                "source_validation_artifact_id": str(item.get("source_validation_artifact_id") or "").strip() or None,
                "memory_record_id": str(item.get("memory_record_id") or "").strip() or None,
                "latest_validation_at": item.get("latest_validation_at"),
                "latest_validation_age_days": item.get("latest_validation_age_days"),
                "lineage": _normalize_lineage(item.get("lineage")),
                "reasons": _normalize_list(item.get("reasons")),
                "risk_audit": _normalize_risk_audit(item.get("risk_audit")),
            }
        )

    family_summary = [
        {
            "family": str(item.get("family") or "").strip() or None,
            "count": int(item.get("count") or 0),
            "promote_count": int(item.get("promote_count") or 0),
            "review_count": int(item.get("review_count") or 0),
            "avg_total_score": item.get("avg_total_score"),
            "max_total_score": item.get("max_total_score"),
        }
        for item in list(active_pool.get("family_summary") or [])[: max(1, int(summary_limit or 5))]
        if isinstance(item, dict)
    ]
    regime_summary = [
        {
            "regime": str(item.get("regime") or "").strip() or None,
            "count": int(item.get("count") or 0),
        }
        for item in list(active_pool.get("regime_summary") or [])[: max(1, int(summary_limit or 5))]
        if isinstance(item, dict)
    ]

    return {
        "active_pool_mode": str(active_pool.get("active_pool_mode") or "").strip() or None,
        "source_count": int(active_pool.get("source_count") or 0),
        "count": int(active_pool.get("count") or 0),
        "strict_count": int(active_pool.get("strict_count") or 0),
        "provisional_count": int(active_pool.get("provisional_count") or 0),
        "provisional_spillover_count": int(active_pool.get("provisional_spillover_count") or 0),
        "excluded_count": int(active_pool.get("excluded_count") or 0),
        "blocked_excluded_count": int(active_pool.get("blocked_excluded_count") or 0),
        "pending_excluded_count": int(active_pool.get("pending_excluded_count") or 0),
        "ineligible_excluded_count": int(active_pool.get("ineligible_excluded_count") or 0),
        "provisional_spillover_policy": dict(active_pool.get("provisional_spillover_policy") or {}),
        "top_candidates": top_candidates,
        "excluded_candidates": excluded_candidates,
        "exclusion_reason_counts": {
            str(key): int(value or 0)
            for key, value in dict(active_pool.get("exclusion_reason_counts") or {}).items()
            if str(key).strip()
        },
        "blocked_exclusion_reason_counts": {
            str(key): int(value or 0)
            for key, value in dict(active_pool.get("blocked_exclusion_reason_counts") or {}).items()
            if str(key).strip()
        },
        "pending_exclusion_reason_counts": {
            str(key): int(value or 0)
            for key, value in dict(active_pool.get("pending_exclusion_reason_counts") or {}).items()
            if str(key).strip()
        },
        "ineligible_exclusion_reason_counts": {
            str(key): int(value or 0)
            for key, value in dict(active_pool.get("ineligible_exclusion_reason_counts") or {}).items()
            if str(key).strip()
        },
        "family_summary": family_summary,
        "regime_summary": regime_summary,
    }


def compact_factor_research_snapshot(
    factor_research: Optional[dict[str, Any]],
) -> dict[str, Any]:
    artifact = dict(factor_research or {})
    summary = dict(artifact.get("summary") or {})
    freshness_repair = dict(artifact.get("freshness_repair") or {})
    return {
        "summary": {
            "active_factor_count": int(summary.get("active_factor_count") or 0),
            "active_candidate_count": int(summary.get("active_candidate_count") or 0),
            "governed_source_candidate_count": int(summary.get("governed_source_candidate_count") or 0),
            "governed_active_registry_candidate_count": int(
                summary.get("governed_active_registry_candidate_count") or 0
            ),
            "governed_blocked_candidate_count": int(summary.get("governed_blocked_candidate_count") or 0),
            "governed_blocked_ratio": summary.get("governed_blocked_ratio"),
            "governed_pending_candidate_count": int(summary.get("governed_pending_candidate_count") or 0),
            "governed_pending_ratio": summary.get("governed_pending_ratio"),
            "governed_ineligible_candidate_count": int(summary.get("governed_ineligible_candidate_count") or 0),
            "governed_ineligible_ratio": summary.get("governed_ineligible_ratio"),
            "governed_latest_candidate_at": summary.get("governed_latest_candidate_at"),
            "governed_freshness_days": summary.get("governed_freshness_days"),
            "ranked_factor_count": int(summary.get("ranked_factor_count") or 0),
            "top_factor_names": list(summary.get("top_factor_names") or []),
            "top_candidate_names": list(summary.get("top_candidate_names") or []),
            "active_family_names": list(summary.get("active_family_names") or []),
            "active_regime_names": list(summary.get("active_regime_names") or []),
            "preferred_strategy_types": list(summary.get("preferred_strategy_types") or []),
            "family_preference_order": list(summary.get("family_preference_order") or []),
            "family_preference_source_mode": summary.get("family_preference_source_mode"),
            "factor_source_mode": summary.get("factor_source_mode"),
            "governed_candidate_pool_mode": summary.get("governed_candidate_pool_mode"),
            "governed_candidate_pool_provisional": bool(summary.get("governed_candidate_pool_provisional")),
            "governed_candidate_pool_strict_count": int(summary.get("governed_candidate_pool_strict_count") or 0),
            "governed_candidate_pool_provisional_count": int(
                summary.get("governed_candidate_pool_provisional_count") or 0
            ),
            "governed_candidate_pool_provisional_spillover_count": int(
                summary.get("governed_candidate_pool_provisional_spillover_count") or 0
            ),
            "governed_candidate_pool_provisional_spillover_policy": dict(
                summary.get("governed_candidate_pool_provisional_spillover_policy") or {}
            ),
            "governed_candidate_pool_provisional_spillover_policy_status": summary.get(
                "governed_candidate_pool_provisional_spillover_policy_status"
            ),
            "governed_candidate_pool_provisional_pending_count": int(
                summary.get("governed_candidate_pool_provisional_pending_count") or 0
            ),
            "governed_candidate_pool_strict_shortfall_count": int(
                summary.get("governed_candidate_pool_strict_shortfall_count") or 0
            ),
            "scheduler_last_run": summary.get("scheduler_last_run"),
            "scheduler_freshness_sec": summary.get("scheduler_freshness_sec"),
            "scheduler_recent_success": bool(summary.get("scheduler_recent_success")),
            "scheduler_llm_validation_status": summary.get("scheduler_llm_validation_status"),
            "governed_exclusion_reason_counts": dict(summary.get("governed_exclusion_reason_counts") or {}),
            "governed_blocking_reason_counts": dict(summary.get("governed_blocking_reason_counts") or {}),
            "governed_pending_reason_counts": dict(summary.get("governed_pending_reason_counts") or {}),
            "governed_ineligible_reason_counts": dict(summary.get("governed_ineligible_reason_counts") or {}),
            "governed_registry_stage_counts": dict(summary.get("governed_registry_stage_counts") or {}),
            "top_candidate_lineage": list(summary.get("top_candidate_lineage") or []),
            "governed_risk_counts": dict(summary.get("governed_risk_counts") or {}),
            "stock_family_allocation_count": int(summary.get("stock_family_allocation_count") or 0),
            "stock_family_allocation_family_counts": dict(summary.get("stock_family_allocation_family_counts") or {}),
            "stock_family_allocation_entropy": summary.get("stock_family_allocation_entropy"),
            "stock_family_allocation_avg_priority": summary.get("stock_family_allocation_avg_priority"),
            "stock_family_allocation_source_mode": summary.get("stock_family_allocation_source_mode"),
            "degraded": bool(summary.get("degraded")),
            "freshness_days": summary.get("freshness_days"),
            "latest_factor_date": summary.get("latest_factor_date"),
            "stale": bool(summary.get("stale")),
            "quality_flags": list(summary.get("quality_flags") or []),
        },
        "active_candidate_pool": _compact_active_candidate_pool(artifact),
        "degraded": bool(artifact.get("degraded")),
        "source_chain": list(artifact.get("source_chain") or []),
        "freshness_repair": {
            "refresh_attempted": bool(freshness_repair.get("refresh_attempted")),
            "refresh_status": freshness_repair.get("refresh_status"),
            "refresh_trigger": freshness_repair.get("refresh_trigger"),
        },
    }


def with_stage_meta(
    stage_name: str,
    trace_id: str,
    payload: Optional[dict],
    *,
    status: StageStatus | str,
    ok: Optional[bool] = None,
    hard_failure: bool = False,
    degraded: Optional[bool] = None,
    skip_reason: Optional[str] = None,
) -> dict:
    return build_stage_result(
        stage_name,
        trace_id,
        payload,
        status=status,
        ok=ok,
        hard_failure=hard_failure,
        degraded=degraded,
        skip_reason=skip_reason,
    )


def record_persistence_failure(
    failures: list[dict[str, Any]],
    operation: str,
    exc: Exception,
    *,
    stage: Optional[str] = None,
) -> None:
    failures.append(
        {
            "operation": str(operation or "unknown"),
            "stage": str(stage or "").strip() or None,
            "error_type": exc.__class__.__name__,
            "error": str(exc),
        }
    )


def _build_pipeline_payload(
    results: dict[str, Any],
    *,
    stage_summary: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    summary = dict(stage_summary or summarize_stage_results(results.get("stages") or {}))
    failed_stages = list(summary.get("failed_stages") or [])
    partial_stages = list(summary.get("partial_stages") or [])
    return {
        "trace_id": results.get("trace_id"),
        "status": results.get("status"),
        "stage_order": list(results.get("stages", {}).keys()),
        "total_stage_count": len(results.get("stages", {})),
        "failed_stage": failed_stages[0] if failed_stages else None,
        "partial_stage": partial_stages[0] if partial_stages else None,
        "stage_status_counts": dict(summary.get("stage_status_counts") or {}),
    }


def apply_run_audit(
    results: dict[str, Any],
    *,
    persistence_failures: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    failures = list(persistence_failures or [])
    stage_summary = summarize_stage_results(results.get("stages") or {})
    summary = dict(results.get("summary") or {})
    combined_skip_reasons: list[str] = []
    for reason in list(stage_summary.get("skip_reasons") or []) + list(summary.get("skip_reasons") or []):
        token = str(reason or "").strip()
        if token and token not in combined_skip_reasons:
            combined_skip_reasons.append(token)
    if summary.get("skip_reason"):
        token = str(summary.get("skip_reason") or "").strip()
        if token and token not in combined_skip_reasons:
            combined_skip_reasons.insert(0, token)

    resolved_status = resolve_run_status(
        results.get("status") or FactoryRunStatus.SUCCESS.value,
        results.get("stages") or {},
        persistence_failure_count=len(failures),
        summary=summary,
    )
    results["status"] = resolved_status.value
    summary.update(stage_summary)
    summary["skip_reasons"] = combined_skip_reasons
    summary["persistence_failure_count"] = len(failures)
    summary["persistence_failures"] = failures
    if "product_success" in summary:
        reason = product_reason(results["status"], results.get("run_id"), summary)
        summary.update(product_success=reason is None, product_reason=reason)
    if not summary.get("skip_reason") and combined_skip_reasons:
        summary["skip_reason"] = combined_skip_reasons[0]
    results["summary"] = summary
    results["pipeline"] = _build_pipeline_payload(results, stage_summary=stage_summary)
    return results


def summarize_refresh_result(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"result_type": type(payload).__name__}
    summary: dict[str, Any] = {}
    for key in ("computed", "errors", "elapsed_seconds", "universe_size", "source", "asof_time"):
        if payload.get(key) is not None:
            summary[key] = payload.get(key)
    flags = list(payload.get("quality_flags") or [])
    if flags:
        summary["quality_flags"] = flags
    return summary


def inject_factor_refresh_meta(artifact: Optional[dict], refresh_meta: dict[str, Any]) -> dict[str, Any]:
    data = dict(artifact or {})
    summary = dict(data.get("summary") or {})
    scheduler_status = dict(data.get("scheduler_status") or {})
    normalized_meta = dict(refresh_meta or {})
    summary.update(
        {
            "auto_refresh_enabled": bool(normalized_meta.get("auto_refresh_enabled")),
            "refresh_attempted": bool(normalized_meta.get("refresh_attempted")),
            "refresh_status": normalized_meta.get("refresh_status"),
            "refresh_trigger": normalized_meta.get("refresh_trigger"),
            "refresh_error": normalized_meta.get("refresh_error"),
            "refreshed_before_build": bool(normalized_meta.get("refreshed_before_build")),
        }
    )
    scheduler_status.update(
        {
            "refresh_attempted": bool(normalized_meta.get("refresh_attempted")),
            "refresh_status": normalized_meta.get("refresh_status"),
            "refresh_error": normalized_meta.get("refresh_error"),
        }
    )
    data["freshness_repair"] = normalized_meta
    data["summary"] = summary
    data["scheduler_status"] = scheduler_status
    return data


def aggregate_vector_submission_metrics(submission_result: Optional[dict]) -> dict:
    items = list((submission_result or {}).get("strategies") or [])
    backend_counts: dict[str, int] = {}
    requested_backend_counts: dict[str, int] = {}
    fallback_count = 0
    latencies: list[float] = []
    profile_count = 0
    for item in items:
        profile_id = item.get("vector_profile_id")
        if profile_id:
            profile_count += 1
        backend = str(item.get("vector_backend_used") or item.get("vector_backend") or "").strip()
        if backend:
            backend_counts[backend] = backend_counts.get(backend, 0) + 1
        requested_backend = str(item.get("vector_backend_requested") or "").strip()
        if requested_backend:
            requested_backend_counts[requested_backend] = requested_backend_counts.get(requested_backend, 0) + 1
        if item.get("vector_fallback_used"):
            fallback_count += 1
        latency = item.get("vector_latency_ms")
        if latency is not None:
            try:
                latencies.append(float(latency))
            except (TypeError, ValueError) as _swallowed:
                logger.warning("Factory reporting fallback: %s: %s", type(_swallowed).__name__, _swallowed)
                pass
    return {
        "vector_profile_count": profile_count,
        "vector_backend_counts": backend_counts,
        "vector_backend_requested_counts": requested_backend_counts,
        "vector_fallback_count": fallback_count,
        "vector_latency_ms_avg": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "vector_latency_ms_max": round(max(latencies), 3) if latencies else None,
    }
