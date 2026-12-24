"""Normalize recorded factory results and summarize capability availability."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import (
    Any,
    Optional,
)

from strategy_factory.api import normalize_run_result_to_detail, normalize_run_result_to_summary


_FACTORY_SUMMARY_OBSERVABILITY_FIELDS = (
    "execution_mode",
    "engine_version",
    "parity_status",
    "artifact_refs",
    "external_llm_provider_health_status",
    "external_llm_provider_control_mode",
    "external_llm_provider_control_reasons",
    "suppressed_generator_modes",
    "feedback_generator_mode_control_mode_counts",
    "external_llm_provider_suppressed",
    "external_llm_provider_cooldown",
    "candidate_local_attempt_count",
    "task_local_attempt_count",
    "cohort_effective_trials",
    "refresh_existing_count",
    "spawn_revision_from_existing_count",
    "unique_family_holding_universe_count",
    "economic_semantics_missing_count",
    "research_only_count",
    "deferred_submission_count",
    "validation_grade_distribution",
    "raw_validation_grade_distribution",
    "effective_validation_grade_distribution",
    "raw_validation_total_score_mean",
    "raw_validation_total_score_p50",
    "raw_validation_total_score_p90",
    "raw_validation_a_rate",
    "raw_validation_b_rate",
    "raw_validation_c_rate",
    "raw_validation_d_rate",
    "strict_incubation_ready_count",
    "strict_incubation_ready_rate",
    "live_candidate_ready_count",
    "live_candidate_ready_rate",
    "raw_b_or_above_count",
    "raw_b_or_above_rate",
    "strict_ready_given_raw_b_count",
    "strict_ready_given_raw_b_rate",
    "live_ready_given_raw_b_count",
    "live_ready_given_raw_b_rate",
    "strict_live_alignment_gap_count",
    "strict_live_alignment_gap_rate",
    "strict_live_alignment_status_counts",
    "validation_family_quality_panel",
    "prediction_quality_distribution",
    "execution_quality_distribution",
    "evidence_alignment_distribution",
    "confidence_contract_ready_rate",
)


def normalize_factory_run_summary_contract(row: Optional[dict]) -> dict:
    raw = dict(row or {})
    if not raw:
        return {}
    dto = normalize_run_result_to_summary(raw).to_dict()
    detail_dto = normalize_run_result_to_detail(raw).to_dict()
    summary_payload = dict(raw.get("summary") or dto.get("summary") or {})
    try:
        from strategy_factory.api.market_views import (
            build_research_window_status,
            hydrate_full_market_topn_payload,
        )

        research_window = {
            **dict(raw.get("research_window") or summary_payload.get("research_window") or {}),
            **build_research_window_status(summary_payload),
        }
        full_market_topn = hydrate_full_market_topn_payload(
            raw.get("full_market_topn")
            or summary_payload.get("full_market_topn")
            or {}
        )
    except Exception:
        research_window = dict(raw.get("research_window") or summary_payload.get("research_window") or {})
        full_market_topn = dict(
            raw.get("full_market_topn")
            or summary_payload.get("full_market_topn")
            or {}
        )
    return {
        **raw,
        **dto,
        "artifact_refs": list(raw.get("artifact_refs") or dto.get("artifact_refs") or []),
        "parity_result": dict(raw.get("parity_result") or dto.get("parity_result") or {}),
        "submission_artifact": dict(
            raw.get("submission_artifact") or detail_dto.get("submission_artifact") or {}
        ),
        "research_window": research_window,
        "full_market_topn": full_market_topn,
    }


def merge_factory_run_summary_observability(
    summary: Optional[dict],
    payload: Optional[dict],
) -> dict:
    merged = dict(summary or {})
    source = dict(payload or {})
    for field in _FACTORY_SUMMARY_OBSERVABILITY_FIELDS:
        value = source.get(field)
        if value in (None, "", [], {}):
            continue
        merged[field] = value
    return merged


def normalize_factory_run_detail_contract(row: Optional[dict]) -> dict:
    raw = dict(row or {})
    if not raw:
        return {}
    dto = normalize_run_result_to_detail(raw).to_dict()
    summary_payload = dict(raw.get("summary") or dto.get("summary") or {})
    try:
        from strategy_factory.api.market_views import (
            build_research_window_status,
            hydrate_full_market_topn_payload,
        )

        research_window = {
            **dict(raw.get("research_window") or summary_payload.get("research_window") or {}),
            **build_research_window_status(summary_payload),
        }
        full_market_topn = hydrate_full_market_topn_payload(
            raw.get("full_market_topn")
            or summary_payload.get("full_market_topn")
            or dict(dict(raw.get("stages") or {}).get("autonomy") or {}).get("full_market_topn")
            or {}
        )
    except Exception:
        research_window = dict(raw.get("research_window") or summary_payload.get("research_window") or {})
        full_market_topn = dict(
            raw.get("full_market_topn")
            or summary_payload.get("full_market_topn")
            or dict(dict(raw.get("stages") or {}).get("autonomy") or {}).get("full_market_topn")
            or {}
        )
    raw_submission_artifact = dict(raw.get("submission_artifact") or {})
    submission_artifact = dict(dto.get("submission_artifact") or {})
    if raw_submission_artifact:
        for key, value in raw_submission_artifact.items():
            if value in (None, "", [], {}):
                continue
            submission_artifact[key] = deepcopy(value)
    raw_stages = dict(raw.get("stages") or {})
    stage_payloads = {
        name: dict(payload or {})
        for name, payload in raw_stages.items()
        if isinstance(payload, dict)
    }
    stage_storage_meta = {
        name: payload
        for name, payload in raw_stages.items()
        if not isinstance(payload, dict)
    }
    return {
        **raw,
        **dto,
        "summary": merge_factory_run_summary_observability(
            raw.get("summary") or {},
            dto,
        ),
        "artifact_refs": list(raw.get("artifact_refs") or dto.get("artifact_refs") or []),
        "parity_result": dict(raw.get("parity_result") or dto.get("parity_result") or {}),
        "stages": stage_payloads or dict(dto.get("stages") or {}),
        "stage_storage_meta": stage_storage_meta,
        "snapshot_summary": dict(raw.get("snapshot_summary") or dto.get("snapshot_summary") or {}),
        "quality_gate": dict(raw.get("quality_gate") or raw.get("gate_report") or dto.get("quality_gate") or {}),
        "research_summary": dict(dto.get("research_summary") or {}),
        "research_plane": dict(dto.get("research_plane") or raw.get("research_plane") or {}),
        "research_artifact": dict(dto.get("research_artifact") or {}),
        "task_artifact": dict(dto.get("task_artifact") or {}),
        "candidate_artifact": dict(dto.get("candidate_artifact") or {}),
        "evidence_artifact": dict(dto.get("evidence_artifact") or {}),
        "governance_plane": dict(dto.get("governance_plane") or raw.get("governance_plane") or {}),
        "gate_artifact": dict(dto.get("gate_artifact") or {}),
        "gate_artifact_v2": dict(dto.get("gate_artifact_v2") or {}),
        "dedup_artifact": dict(dto.get("dedup_artifact") or {}),
        "submission_artifact": submission_artifact,
        "governance_evidence_artifact": dict(dto.get("governance_evidence_artifact") or {}),
        "gate_a": dict(dto.get("gate_a") or {}),
        "gate_b": dict(dto.get("gate_b") or {}),
        "gate_c": dict(dto.get("gate_c") or {}),
        "protocol_versions": dict(dto.get("protocol_versions") or {}),
        "prediction_trace_summary": dict(dto.get("prediction_trace_summary") or {}),
        "prediction_trace_ledger": dict(dto.get("prediction_trace_ledger") or {}),
        "feedback_summary": dict(dto.get("feedback_summary") or {}),
        "incubation_summary": dict(dto.get("incubation_summary") or {}),
        "live_ready_summary": dict(dto.get("live_ready_summary") or {}),
        "research_window": research_window,
        "full_market_topn": full_market_topn,
    }


def _build_capability_health_entry(
    *,
    supported: bool,
    enabled: bool,
    dependency_ready: bool,
    recent_run_ready: bool,
    degraded_reason: Optional[str] = None,
) -> dict[str, Any]:
    healthy = bool(supported and enabled and dependency_ready and recent_run_ready)
    reason = str(degraded_reason or "").strip() or None
    if reason is None:
        if not supported:
            reason = "storage_contract_missing"
        elif not enabled:
            reason = "feature_disabled"
        elif not dependency_ready:
            reason = "dependency_probe_failed"
        elif not recent_run_ready:
            reason = "missing_recent_run_evidence"
    return {
        "supported": bool(supported),
        "enabled": bool(enabled),
        "healthy": bool(healthy),
        "degraded_reason": reason,
        "last_checked_at": datetime.now(timezone.utc).isoformat(),
    }


def build_factory_capability_health(
    db,
    *,
    factory_constants: Optional[dict[str, Any]] = None,
    latest_run: Optional[dict[str, Any]] = None,
) -> dict[str, dict[str, Any]]:
    constants = dict(factory_constants or {})
    run_payload = dict(latest_run or {})
    parity_result = dict(run_payload.get("parity_result") or {})
    latest_status = str(run_payload.get("status") or "").strip().lower()
    parity_status = str(parity_result.get("status") or "").strip().lower()
    recent_run_ready = bool(run_payload) and latest_status not in {"failed", "error"}
    recent_run_reason = None
    if not run_payload:
        recent_run_reason = "missing_recent_run_evidence"
    elif latest_status in {"failed", "error"}:
        recent_run_reason = "latest_run_failed"
    elif parity_status in {"mismatch", "shadow_failed"}:
        recent_run_ready = False
        recent_run_reason = "latest_parity_mismatch"

    def _entry(
        *,
        supported: bool,
        enabled: bool = True,
        dependency_ready: bool = True,
        require_recent_run: bool = False,
    ) -> dict[str, Any]:
        return _build_capability_health_entry(
            supported=supported,
            enabled=enabled,
            dependency_ready=dependency_ready,
            recent_run_ready=(recent_run_ready if require_recent_run else True),
            degraded_reason=(recent_run_reason if require_recent_run else None),
        )

    health = {
        "factory_runs": _entry(
            supported=hasattr(db, "save_strategy_factory_run") and hasattr(db, "get_latest_strategy_factory_run"),
            require_recent_run=True,
        ),
        "factory_dispatch": _entry(
            supported=hasattr(db, "create_strategy_factory_dispatch")
            and hasattr(db, "get_strategy_factory_dispatch"),
            require_recent_run=True,
        ),
        "factory_bulk_lane": _entry(
            supported=hasattr(db, "list_stock_universe") and hasattr(db, "save_strategy_factory_run"),
            enabled=bool(constants.get("STOCK_STRATEGY_MATRIX_ENABLED")),
            require_recent_run=True,
        ),
        "paper_incubation": _entry(
            supported=hasattr(db, "save_strategy_incubation_account")
            and hasattr(db, "save_strategy_incubation_metric"),
        ),
        "paper_trading": _entry(
            supported=hasattr(db, "save_paper_account")
            and hasattr(db, "save_paper_order")
            and hasattr(db, "get_paper_nav_rows"),
        ),
        "incubation_pipeline": _entry(
            supported=hasattr(db, "save_strategy_incubation_pipeline_snapshot")
            and hasattr(db, "list_strategy_incubation_metrics"),
        ),
        "runtime_risk": _entry(
            supported=hasattr(db, "save_strategy_runtime_risk_event"),
        ),
        "runtime_controls": _entry(
            supported=hasattr(db, "save_strategy_runtime_control")
            and hasattr(db, "get_strategy_runtime_control"),
        ),
        "runtime_alerting": _entry(
            supported=hasattr(db, "save_strategy_runtime_alert")
            and hasattr(db, "list_strategy_runtime_alerts"),
        ),
        "promotion_pipeline": _entry(
            supported=hasattr(db, "save_strategy_promotion_review")
            and hasattr(db, "get_latest_strategy_promotion_review"),
        ),
        "projection_snapshots": _entry(
            supported=hasattr(db, "save_strategy_projection_snapshot")
            and hasattr(db, "get_latest_strategy_projection_snapshot"),
        ),
        "vector_platform": _entry(
            supported=hasattr(db, "save_strategy_vector_profile")
            and hasattr(db, "save_vector_index_registry"),
        ),
        "ai_generation": _entry(
            supported=hasattr(db, "save_strategy_generation_experiment")
            and hasattr(db, "save_strategy_task_run"),
        ),
        "quality_governance": _entry(
            supported=hasattr(db, "save_strategy_quality_report")
            and hasattr(db, "list_strategy_status_events"),
        ),
        "runtime_cycle": _entry(
            supported=hasattr(db, "save_strategy_task_run")
            and hasattr(db, "save_strategy_incubation_metric"),
        ),
    }
    return health
