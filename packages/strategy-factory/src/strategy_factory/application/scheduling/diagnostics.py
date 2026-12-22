"""Build research-task lineage, diagnostics, external provider counts and audit records."""

from __future__ import annotations

from typing import Any, List, Optional

from ...contracts.research_plane_contract import build_task_artifact
from ...domain.strategy_profile import apply_candidate_strategy_profile
from ...domain.targets import (
    _extract_target_codes_from_payload,
    _normalize_target_codes,
    _normalize_research_task_contract,
)
from ..runtime import _call_optional_async
from ..utils import _extract_event_context


def _build_task_source_counts(tasks: List[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for task in list(tasks or []):
        source = str((task or {}).get("task_source") or "unknown").strip() or "unknown"
        counts[source] = counts.get(source, 0) + 1
    return counts


def extract_cycle_candidates(cycle: dict) -> list[dict]:
    generation = dict((cycle or {}).get("generation") or {})
    candidates = generation.get("candidates")
    if isinstance(candidates, list):
        return list(candidates)
    return list((cycle or {}).get("candidates") or [])


def _merge_explicit_stock_pool(base: Optional[dict], target_symbols: list[str]) -> dict:
    pool = dict(base or {})
    normalized = _normalize_target_codes(target_symbols, limit=12)
    if not normalized:
        return pool
    pool["selection_mode"] = pool.get("selection_mode") or "explicit"
    pool["symbols"] = normalized
    return pool


def enrich_candidate_targeting(candidate: Optional[dict], task: Optional[dict] = None) -> dict:
    item = dict(candidate or {})
    if not item:
        return {}

    base_task = dict(task or {})
    current_task = dict(item.get("research_task") or {})
    merged_task = {**base_task, **current_task}
    merged_task_event_context = {
        **dict(base_task.get("event_context") or {}),
        **dict(current_task.get("event_context") or {}),
    }
    if merged_task_event_context:
        merged_task["event_context"] = merged_task_event_context
    if merged_task:
        item["research_task"] = merged_task

    merged_event_context = {
        **merged_task_event_context,
        **dict(item.get("event_context") or {}),
    }
    if merged_event_context:
        item["event_context"] = merged_event_context

    target_symbols = _extract_target_codes_from_payload(item, limit=12)
    if not target_symbols:
        return item

    item["target_symbols"] = list(target_symbols)
    item["stock_pool"] = _merge_explicit_stock_pool(item.get("stock_pool"), target_symbols)

    params = dict(item.get("params") or {})
    if params:
        params["target_symbols"] = list(target_symbols)
        params["stock_pool"] = _merge_explicit_stock_pool(params.get("stock_pool"), target_symbols)
        if merged_task and not params.get("research_task"):
            params["research_task"] = dict(merged_task)
        dsl = dict(params.get("dsl") or {})
        if dsl:
            metadata = dict(dsl.get("metadata") or {})
            metadata["target_symbols"] = list(target_symbols)
            metadata["stock_pool"] = _merge_explicit_stock_pool(metadata.get("stock_pool"), target_symbols)
            dsl["metadata"] = metadata
            params["dsl"] = dsl
        item["params"] = params

    tags = list(item.get("tags") or [])
    if "targeted_universe" not in tags:
        item["tags"] = [*tags, "targeted_universe"]
    return apply_candidate_strategy_profile(item, research_task=merged_task or task)


def extract_cycle_experiments(cycle: dict) -> list[dict]:
    experiments = (cycle or {}).get("experiments")
    if isinstance(experiments, dict):
        return list(experiments.get("items") or [])
    if isinstance(experiments, list):
        return list(experiments)
    return list((cycle or {}).get("experiment_records") or [])


def extract_cycle_llm_generation(cycle: dict) -> dict:
    llm_generation = (cycle or {}).get("llm_generation")
    if isinstance(llm_generation, dict):
        return dict(llm_generation)
    generation = dict((cycle or {}).get("generation") or {})
    return dict(generation.get("llm_generation") or {})


def extract_cycle_generated_count(cycle: dict) -> int:
    value = (cycle or {}).get("generated_count")
    if value is None:
        value = dict((cycle or {}).get("generation") or {}).get("count")
    if value is None:
        value = len(extract_cycle_candidates(cycle))
    return int(value or 0)


def extract_cycle_reviewed_count(cycle: dict) -> int:
    value = (cycle or {}).get("reviewed_count")
    if value is None:
        value = dict((cycle or {}).get("review") or {}).get("reviewed_count")
    return int(value or 0)


def extract_cycle_lifecycle(cycle: dict) -> dict:
    lifecycle = (cycle or {}).get("lifecycle")
    return dict(lifecycle) if isinstance(lifecycle, dict) else {}


def _build_event_task_evidence_items(task: dict) -> List[dict]:
    event_context = _extract_event_context(task)
    task_key = str((task or {}).get("task_key") or (task or {}).get("task_id") or "").strip()
    event_id = str(event_context.get("event_id") or "").strip()
    if not task_key or not event_id:
        return []

    evidence_bundle = dict((task or {}).get("evidence_bundle") or {})
    score_summary = dict(event_context.get("score_summary") or {})
    theme_code = str(event_context.get("theme_code") or "").strip()
    supporting_reasons = list(event_context.get("supporting_reasons") or [])
    target_symbols = list(event_context.get("target_symbols") or [])
    symbol_details = {
        str((item or {}).get("code") or (item or {}).get("symbol") or "").strip(): dict(item or {})
        for item in list(evidence_bundle.get("symbol_details") or [])
        if str((item or {}).get("code") or (item or {}).get("symbol") or "").strip()
    }
    summary_weight = float(score_summary.get("avg_final_score") or 0.0)
    items: List[dict] = [
        {
            "task_key": task_key,
            "event_id": event_id,
            "theme_code": theme_code,
            "symbol": None,
            "evidence_type": "event_theme_context",
            "weight": summary_weight,
            "evidence_payload": {**event_context, "snapshot_date": (task or {}).get("snapshot_date")},
        }
    ]
    for reason in supporting_reasons[:4]:
        items.append(
            {
                "task_key": task_key,
                "event_id": event_id,
                "theme_code": theme_code,
                "symbol": None,
                "evidence_type": "supporting_reason",
                "weight": summary_weight,
                "evidence_payload": {
                    "reason": reason,
                    "event_id": event_id,
                    "theme_code": theme_code,
                    "direction": event_context.get("direction"),
                    "horizon": event_context.get("horizon"),
                },
            }
        )
    for rank, symbol in enumerate(target_symbols[:5], 1):
        detail = symbol_details.get(symbol) or {}
        items.append(
            {
                "task_key": task_key,
                "event_id": event_id,
                "theme_code": theme_code,
                "symbol": symbol,
                "evidence_type": "target_symbol",
                "weight": round(max(summary_weight - (rank - 1) * 0.05, 0.0), 4),
                "evidence_payload": {
                    "symbol": symbol,
                    "rank": rank,
                    "event_id": event_id,
                    "theme_code": theme_code,
                    "event_summary": event_context.get("event_summary"),
                    "direction": event_context.get("direction"),
                    "horizon": event_context.get("horizon"),
                    "score_summary": score_summary,
                    "symbol_detail": detail,
                },
            }
        )
    return items


def _compact_task_mapping(
    payload: Optional[dict[str, Any]],
    *,
    keys: tuple[str, ...],
) -> dict[str, Any]:
    source = dict(payload or {})
    result: dict[str, Any] = {}
    for key in keys:
        value = source.get(key)
        if value in (None, "", [], {}):
            continue
        result[key] = value
    return result


def build_task_scan_artifact(
    report: Optional[dict[str, Any]],
    *,
    task_source_counts: Optional[dict[str, Any]] = None,
    event_task_count: Optional[int] = None,
    snapshot_task_count: Optional[int] = None,
    bulk_stock_task_count: Optional[int] = None,
) -> dict[str, Any]:
    payload = dict(report or {})
    summary = dict(payload.get("summary") or {})
    source_counts = dict(task_source_counts or summary.get("task_sources") or {})
    resolved_event_task_count = (
        int(event_task_count) if event_task_count is not None else int(summary.get("event_task_count") or 0)
    )
    resolved_snapshot_task_count = (
        int(snapshot_task_count) if snapshot_task_count is not None else int(source_counts.get("snapshot") or 0)
    )
    resolved_bulk_stock_task_count = (
        int(bulk_stock_task_count)
        if bulk_stock_task_count is not None
        else int(summary.get("bulk_stock_task_count") or source_counts.get("bulk_stock_matrix") or 0)
    )
    return build_task_artifact(
        {
            "task_scan": payload,
            "task_source_counts": source_counts,
            "event_task_count": resolved_event_task_count,
            "snapshot_task_count": resolved_snapshot_task_count,
            "bulk_stock_task_count": resolved_bulk_stock_task_count,
        }
    )


def normalize_external_request_status(status: Any) -> str:
    return str(status or "").strip().lower() or "unknown"


def summarize_external_request_status_counts(
    requests: Optional[list[dict[str, Any]]],
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in list(requests or []):
        status = normalize_external_request_status(dict(item or {}).get("status"))
        counts[status] = counts.get(status, 0) + 1
    return counts


def count_external_network_requests(
    requests: Optional[list[dict[str, Any]]],
) -> int:
    total = 0
    for item in list(requests or []):
        payload = dict(item or {})
        status = normalize_external_request_status(payload.get("status"))
        if status in {"compatibility_skip", "cooldown_skip"}:
            continue
        metrics = dict(payload.get("request_metrics") or {})
        try:
            attempt_count = int(metrics.get("attempt_count") or 0)
        except Exception:
            attempt_count = 0
        total += max(attempt_count, 1)
    return total


def count_external_real_requests(
    requests: Optional[list[dict[str, Any]]],
) -> int:
    total = 0
    for item in list(requests or []):
        status = normalize_external_request_status(dict(item or {}).get("status"))
        if status in {"compatibility_skip", "cooldown_skip"}:
            continue
        total += 1
    return total


def request_is_compatibility_failure(
    request: Optional[dict[str, Any]],
) -> bool:
    payload = dict(request or {})
    status = normalize_external_request_status(payload.get("status"))
    if status in {"compatibility_skip", "cooldown_skip"}:
        return False
    metrics = dict(payload.get("request_metrics") or {})
    metric_status = normalize_external_request_status(metrics.get("status"))
    error_type = str(payload.get("error_type") or metrics.get("last_error_type") or "").strip().lower()
    error_text = str(payload.get("error") or metrics.get("last_error") or "").strip().lower()
    return (
        metric_status == "compatibility_failed"
        or error_type == "providercompatibilityerror"
        or "missing extractable content" in error_text
    )


def request_is_empty_200_response(
    request: Optional[dict[str, Any]],
) -> bool:
    payload = dict(request or {})
    metrics = dict(payload.get("request_metrics") or {})
    if bool(metrics.get("empty_200_response")):
        return True
    if not request_is_compatibility_failure(payload):
        return False
    error_text = str(payload.get("error") or metrics.get("last_error") or "").strip().lower()
    return "missing extractable content" in error_text


def _summarize_task_llm_generation(llm_generation: Optional[dict[str, Any]]) -> dict[str, Any]:
    payload = dict(llm_generation or {})
    external = dict(payload.get("external_provider") or {})
    requests = list(external.get("requests") or [])
    external_summary = _compact_task_mapping(
        external,
        keys=(
            "enabled",
            "provider",
            "model",
            "status",
            "selected_count",
            "viable_selected_count",
            "fallback_count",
            "elapsed_seconds",
            "last_error_type",
            "last_error",
            "stage_attempt_count",
            "network_request_count",
            "real_request_count",
            "compatibility_skip_count",
            "cooldown_skip_count",
            "compatibility_failure_count",
            "compatibility_failure_ratio",
            "effective_response_count",
            "effective_response_ratio",
            "empty_200_response_count",
        ),
    )
    request_status_counts = dict(
        external.get("request_status_counts") or {}
    ) or summarize_external_request_status_counts(requests)
    if requests:
        real_request_count = int(external.get("real_request_count") or count_external_real_requests(requests))
        compatibility_failure_count = int(
            external.get("compatibility_failure_count")
            or sum(1 for item in requests if request_is_compatibility_failure(item))
        )
        effective_response_count = int(
            external.get("effective_response_count")
            or sum(
                1
                for item in requests
                if normalize_external_request_status(dict(item or {}).get("status")) == "succeeded"
            )
        )
        empty_200_response_count = int(
            external.get("empty_200_response_count")
            or sum(1 for item in requests if request_is_empty_200_response(item))
        )
        external_summary["request_count"] = len(requests)
        external_summary["stage_attempt_count"] = int(external.get("stage_attempt_count") or len(requests))
        external_summary["network_request_count"] = int(
            external.get("network_request_count") or count_external_network_requests(requests)
        )
        external_summary["real_request_count"] = real_request_count
        external_summary["compatibility_skip_count"] = int(
            external.get("compatibility_skip_count") or request_status_counts.get("compatibility_skip", 0)
        )
        external_summary["cooldown_skip_count"] = int(
            external.get("cooldown_skip_count") or request_status_counts.get("cooldown_skip", 0)
        )
        external_summary["compatibility_failure_count"] = compatibility_failure_count
        external_summary["effective_response_count"] = effective_response_count
        external_summary["empty_200_response_count"] = empty_200_response_count
        external_summary["compatibility_failure_ratio"] = (
            external.get("compatibility_failure_ratio")
            if external.get("compatibility_failure_ratio") is not None
            else (round(compatibility_failure_count / real_request_count, 4) if real_request_count else 0.0)
        )
        external_summary["effective_response_ratio"] = (
            external.get("effective_response_ratio")
            if external.get("effective_response_ratio") is not None
            else (round(effective_response_count / real_request_count, 4) if real_request_count else 0.0)
        )
    elif request_status_counts:
        external_summary["request_count"] = int(external.get("stage_attempt_count") or 0)
    if external.get("request_limits"):
        external_summary["request_limits"] = list(external.get("request_limits") or [])[:4]
    if request_status_counts:
        external_summary["request_status_counts"] = request_status_counts
    if requests:
        external_summary["requests_preview"] = [
            {
                **_compact_task_mapping(
                    dict(item or {}),
                    keys=(
                        "request_index",
                        "request_limit",
                        "status",
                        "returned_candidate_count",
                        "compiled_candidate_count",
                        "non_executable_candidate_count",
                        "viable_candidate_count",
                        "open_dsl_candidate_count",
                        "open_dsl_compiled_candidate_count",
                        "open_dsl_viable_candidate_count",
                        "open_dsl_rejected_count",
                        "error_type",
                        "error",
                    ),
                ),
                "request_metrics": _compact_task_mapping(
                    dict((item or {}).get("request_metrics") or {}),
                    keys=(
                        "attempt_count",
                        "prompt_chars",
                        "response_chars",
                        "elapsed_seconds",
                        "last_error_type",
                        "last_error",
                    ),
                ),
            }
            for item in requests[:3]
        ]
    analysis = dict(external.get("analysis") or {})
    if analysis:
        external_summary["analysis"] = _compact_task_mapping(
            analysis,
            keys=(
                "style_bias",
                "market_regime",
                "theme",
                "direction",
                "risk_hint",
                "confidence",
            ),
        )
    summary = _compact_task_mapping(
        payload,
        keys=(
            "requested_limit",
            "market_frame_ready",
            "market_frame_rows",
            "market_frame_source",
            "selected_count",
            "pipeline_run_timeout_sec",
            "pipeline_staged_fallback_reason",
            "task_timeout_skip",
            "task_timeout_sec",
            "task_timeout_policy",
            "requeue_recommended",
        ),
    )
    if payload.get("selected_generators"):
        summary["selected_generators"] = dict(payload.get("selected_generators") or {})
    if payload.get("pipeline_staged_fallback_counts"):
        summary["pipeline_staged_fallback_counts"] = dict(payload.get("pipeline_staged_fallback_counts") or {})
    if payload.get("pipeline_staged_stage_fallback_reasons"):
        summary["pipeline_staged_stage_fallback_reasons"] = dict(
            payload.get("pipeline_staged_stage_fallback_reasons") or {}
        )
    if payload.get("pipeline_staged_invalid_output_stage_ids"):
        summary["pipeline_staged_invalid_output_stage_ids"] = list(
            payload.get("pipeline_staged_invalid_output_stage_ids") or []
        )
    if payload.get("research_context_summary"):
        summary["research_context_summary"] = dict(payload.get("research_context_summary") or {})
    if external_summary:
        summary["external_provider"] = external_summary
    return {key: value for key, value in summary.items() if value not in (None, "", [], {})}


def _summarize_research_task_for_task_run(task: Optional[dict[str, Any]]) -> dict[str, Any]:
    payload = _normalize_research_task_contract(task or {}) if task else {}
    summary = _compact_task_mapping(
        payload,
        keys=(
            "task_id",
            "task_key",
            "task_source",
            "opportunity_type",
            "theme_code",
            "event_id",
            "candidate_family",
            "factor_name",
            "generation_limit",
            "source_candidate_artifact_id",
            "task_run_id",
            "evidence_count",
            "preference_strength",
            "validation_focus",
        ),
    )
    target_symbols = list(payload.get("target_symbols") or [])
    if target_symbols:
        summary["target_symbols"] = target_symbols[:12]
    preferred_strategy_types = [
        str(item).strip()
        for item in list(payload.get("preferred_strategy_types") or payload.get("strategy_preferences") or [])
        if str(item).strip()
    ]
    if preferred_strategy_types:
        summary["preferred_strategy_types"] = preferred_strategy_types[:6]
        summary["strategy_preferences"] = preferred_strategy_types[:6]
    allowed_strategy_types = [
        str(item).strip() for item in list(payload.get("allowed_strategy_types") or []) if str(item).strip()
    ]
    if allowed_strategy_types:
        summary["allowed_strategy_types"] = allowed_strategy_types[:6]
    evidence_refs = list(payload.get("evidence_refs") or [])
    if evidence_refs:
        summary["evidence_preview"] = [
            _compact_task_mapping(
                dict(item or {}),
                keys=("id", "evidence_type", "symbol", "weight"),
            )
            for item in evidence_refs[:3]
        ]
    return summary


def build_research_task_run_result_summary(task_result: Optional[dict[str, Any]]) -> dict[str, Any]:
    payload = dict(task_result or {})
    summary = {
        "storage_mode": "summary_only",
        "task": _summarize_research_task_for_task_run(payload.get("task")),
        "task_run_id": payload.get("task_run_id"),
        "task_source": payload.get("task_source"),
        "event_id": payload.get("event_id"),
        "theme_code": payload.get("theme_code"),
        "evidence_count": int(payload.get("evidence_count") or 0),
        "status": payload.get("status"),
        "generated_count": int(payload.get("generated_count") or 0),
        "reviewed_count": int(payload.get("reviewed_count") or 0),
        "external_llm_status": payload.get("external_llm_status"),
        "llm_generation": _summarize_task_llm_generation(payload.get("llm_generation")),
        "lifecycle": dict(payload.get("lifecycle") or {}),
        "lifecycle_summary": dict(payload.get("lifecycle_summary") or {}),
    }
    if payload.get("error") not in (None, ""):
        summary["error"] = payload.get("error")
    return {key: value for key, value in summary.items() if value not in (None, "", [], {})}


async def persist_task_evidence(db, task: dict) -> List[dict]:
    saved_rows: List[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in _build_event_task_evidence_items(task):
        dedupe_key = (
            str(item.get("task_key") or ""),
            str(item.get("evidence_type") or ""),
            str(item.get("symbol") or ""),
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        row = await _call_optional_async(db, "save_factory_task_evidence", item, default=None)
        if row is not None:
            saved_rows.append(dict(row))
    return saved_rows


def aggregate_task_lifecycle_metrics(task_results: List[dict], lifecycle: Any) -> dict:
    lifecycle_state_counts: dict[str, int] = {}
    phase_status_counts: dict[str, int] = {}
    failed_phase_counts: dict[str, int] = {}
    observable_phases: list[str] = []
    for item in list(task_results or []):
        lifecycle_summary = dict(item.get("lifecycle_summary") or {})
        state = str(lifecycle_summary.get("state") or "unknown")
        lifecycle_state_counts[state] = lifecycle_state_counts.get(state, 0) + 1
        for status, count in dict(lifecycle_summary.get("phase_status_counts") or {}).items():
            phase_status_counts[str(status)] = phase_status_counts.get(str(status), 0) + int(count or 0)
        failed_phase = str(lifecycle_summary.get("failed_phase") or "").strip()
        if failed_phase:
            failed_phase_counts[failed_phase] = failed_phase_counts.get(failed_phase, 0) + 1
        phase_order = list(lifecycle_summary.get("phase_order") or [])
        if phase_order:
            observable_phases = phase_order
    return {
        "lifecycle_state_counts": lifecycle_state_counts,
        "phase_status_counts": phase_status_counts,
        "failed_phase_counts": failed_phase_counts,
        "observable_phases": observable_phases or list(lifecycle.AUTONOMY_PHASE_ORDER),
    }
