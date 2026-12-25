"""请求、网络调用、跳过、空响应和兼容性失败分别计数。"""
from __future__ import annotations

from typing import Any, Optional


_NON_REQUEST_SKIP_STATUSES = {"compatibility_skip", "cooldown_skip"}


def _normalize_external_request_status(status: Any) -> str:
    return str(status or "").strip().lower() or "unknown"


def _count_external_request_statuses(requests: Optional[list[dict[str, Any]]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in list(requests or []):
        status = _normalize_external_request_status(dict(item or {}).get("status"))
        counts[status] = counts.get(status, 0) + 1
    return counts


def _count_external_network_requests(requests: Optional[list[dict[str, Any]]]) -> int:
    total = 0
    for item in list(requests or []):
        payload = dict(item or {})
        status = _normalize_external_request_status(payload.get("status"))
        if status in _NON_REQUEST_SKIP_STATUSES:
            continue
        metrics = dict(payload.get("request_metrics") or {})
        try:
            attempt_count = int(metrics.get("attempt_count") or 0)
        except Exception:
            attempt_count = 0
        total += max(attempt_count, 1)
    return total


def _count_external_real_requests(requests: Optional[list[dict[str, Any]]]) -> int:
    total = 0
    for item in list(requests or []):
        status = _normalize_external_request_status(dict(item or {}).get("status"))
        if status in _NON_REQUEST_SKIP_STATUSES:
            continue
        total += 1
    return total


def _request_is_compatibility_failure(request: Optional[dict[str, Any]]) -> bool:
    payload = dict(request or {})
    status = _normalize_external_request_status(payload.get("status"))
    if status in _NON_REQUEST_SKIP_STATUSES:
        return False
    metrics = dict(payload.get("request_metrics") or {})
    metric_status = _normalize_external_request_status(metrics.get("status"))
    error_type = str(payload.get("error_type") or metrics.get("last_error_type") or "").strip().lower()
    error_text = str(payload.get("error") or metrics.get("last_error") or "").strip().lower()
    return (
        metric_status == "compatibility_failed"
        or error_type == "providercompatibilityerror"
        or "missing extractable content" in error_text
    )


def _request_is_empty_200_response(request: Optional[dict[str, Any]]) -> bool:
    payload = dict(request or {})
    status = _normalize_external_request_status(payload.get("status"))
    if status in _NON_REQUEST_SKIP_STATUSES:
        return False
    metrics = dict(payload.get("request_metrics") or {})
    if bool(metrics.get("empty_200_response")):
        return True
    if not _request_is_compatibility_failure(payload):
        return False
    error_text = str(payload.get("error") or metrics.get("last_error") or "").strip().lower()
    return "missing extractable content" in error_text


def _count_external_compatibility_failures(requests: Optional[list[dict[str, Any]]]) -> int:
    return sum(1 for item in list(requests or []) if _request_is_compatibility_failure(item))


def _count_external_effective_responses(requests: Optional[list[dict[str, Any]]]) -> int:
    total = 0
    for item in list(requests or []):
        if _normalize_external_request_status(dict(item or {}).get("status")) == "succeeded":
            total += 1
    return total


def _count_external_empty_200_responses(requests: Optional[list[dict[str, Any]]]) -> int:
    return sum(1 for item in list(requests or []) if _request_is_empty_200_response(item))


def _pipeline_report_has_provider_output_format_failure(report: Optional[dict[str, Any]]) -> bool:
    payload = dict(report or {})
    provenance = dict(payload.get("pipeline_provenance") or {})
    stages = dict(provenance.get("stages") or {})
    for stage_payload in stages.values():
        stage = dict(stage_payload or {})
        metrics = dict(stage.get("llm_error_metrics") or {})
        if bool(metrics.get("local_fallback_suppressed")):
            return True
        if str(metrics.get("suppression_reason") or "").strip().lower() == "provider_output_format_failure":
            return True
    external_provider = dict(payload.get("external_provider") or {})
    for request in list(external_provider.get("requests") or []):
        request_payload = dict(request or {})
        metrics = dict(request_payload.get("request_metrics") or {})
        if bool(metrics.get("local_fallback_suppressed")):
            return True
        if str(metrics.get("suppression_reason") or "").strip().lower() == "provider_output_format_failure":
            return True
    return False


def _finalize_external_provider_report(external_provider: Optional[dict[str, Any]]) -> dict[str, Any]:
    summary = dict(external_provider or {})
    requests = list(summary.get("requests") or [])
    status_counts = dict(summary.get("request_status_counts") or {}) or _count_external_request_statuses(requests)
    stage_attempt_count = int(summary.get("stage_attempt_count") or len(requests))
    network_request_count = int(summary.get("network_request_count") or _count_external_network_requests(requests))
    real_request_count = int(summary.get("real_request_count") or _count_external_real_requests(requests))
    compatibility_failure_count = int(
        summary.get("compatibility_failure_count") or _count_external_compatibility_failures(requests)
    )
    effective_response_count = int(
        summary.get("effective_response_count") or _count_external_effective_responses(requests)
    )
    empty_200_response_count = int(
        summary.get("empty_200_response_count") or _count_external_empty_200_responses(requests)
    )

    summary["stage_attempt_count"] = stage_attempt_count
    summary["network_request_count"] = network_request_count
    summary["real_request_count"] = real_request_count
    summary["compatibility_skip_count"] = int(
        summary.get("compatibility_skip_count")
        or status_counts.get("compatibility_skip", 0)
    )
    summary["cooldown_skip_count"] = int(
        summary.get("cooldown_skip_count")
        or status_counts.get("cooldown_skip", 0)
    )
    summary["compatibility_failure_count"] = compatibility_failure_count
    summary["effective_response_count"] = effective_response_count
    summary["empty_200_response_count"] = empty_200_response_count
    summary["compatibility_failure_ratio"] = (
        round(compatibility_failure_count / real_request_count, 4) if real_request_count else 0.0
    )
    summary["effective_response_ratio"] = (
        round(effective_response_count / real_request_count, 4) if real_request_count else 0.0
    )
    if status_counts:
        summary["request_status_counts"] = status_counts
    requests = list(summary.get("requests") or [])
    if requests:
        summary["open_dsl_candidate_count"] = int(
            summary.get("open_dsl_candidate_count")
            or sum(int(dict(item or {}).get("open_dsl_candidate_count") or 0) for item in requests)
        )
        summary["open_dsl_compiled_candidate_count"] = int(
            summary.get("open_dsl_compiled_candidate_count")
            or sum(int(dict(item or {}).get("open_dsl_compiled_candidate_count") or 0) for item in requests)
        )
        summary["open_dsl_viable_candidate_count"] = int(
            summary.get("open_dsl_viable_candidate_count")
            or sum(int(dict(item or {}).get("open_dsl_viable_candidate_count") or 0) for item in requests)
        )
        summary["open_dsl_rejected_count"] = int(
            summary.get("open_dsl_rejected_count")
            or sum(int(dict(item or {}).get("open_dsl_rejected_count") or 0) for item in requests)
        )
    return summary


def build_stage_request_report(
    stages: dict[str, Any],
    *,
    selected_count: int,
    pipeline_error: str | None,
    provider: str | None,
    model: str | None,
) -> dict[str, Any]:
    """Collect stage outcomes without treating compatibility or cooldown skips as network traffic."""
    stage_requests: list[dict[str, Any]] = []
    llm_attempt_count = 0
    llm_success_count = 0
    llm_elapsed_seconds = 0.0
    last_error = None
    last_error_type = None
    for stage_id, stage_result in stages.items():
        stage_error = getattr(stage_result, "llm_error", None) or stage_result.error
        stage_error_type = getattr(stage_result, "llm_error_type", None)
        stage_error_metrics = dict(getattr(stage_result, "llm_error_metrics", {}) or {})
        if stage_error and last_error is None:
            last_error = stage_error
            last_error_type = stage_error_type or (
                stage_error.split(":", 1)[0] if ":" in stage_error else stage_error
            )
        if not getattr(stage_result, "llm_attempted", False):
            continue
        llm_attempt_count += 1
        llm_elapsed_seconds += float(stage_result.elapsed_sec or 0.0)
        if not stage_result.used_fallback:
            llm_success_count += 1
        request_status = "succeeded"
        if stage_result.used_fallback:
            metric_status = _normalize_external_request_status(stage_error_metrics.get("status"))
            request_status = metric_status if metric_status in _NON_REQUEST_SKIP_STATUSES else "fallback"
        request_attempt_count = 0
        if request_status not in _NON_REQUEST_SKIP_STATUSES:
            try:
                request_attempt_count = int(stage_error_metrics.get("attempt_count") or 0)
            except Exception:
                request_attempt_count = 0
            request_attempt_count = max(request_attempt_count, 1)
        request_metrics = {
            "status": stage_error_metrics.get("status"),
            "attempt_count": request_attempt_count,
            "prompt_chars": int(stage_result.prompt_chars or 0),
            "response_chars": int(stage_result.response_chars or 0),
            "elapsed_seconds": round(float(stage_result.elapsed_sec or 0.0), 4),
            "last_error_type": stage_error_type,
            "last_error": stage_error,
            "last_error_status_code": (
                stage_error_metrics.get("last_error_status_code")
                or stage_error_metrics.get("status_code")
            ),
            "empty_200_response": bool(stage_error_metrics.get("empty_200_response")),
        }
        for key in (
            "local_fallback_suppressed",
            "suppression_reason",
            "validation_failure_reason",
            "output_keys",
        ):
            if key in stage_error_metrics:
                request_metrics[key] = stage_error_metrics.get(key)
        stage_requests.append(
            {
                "stage_id": stage_id,
                "status": request_status,
                "used_fallback": bool(stage_result.used_fallback),
                "elapsed_seconds": round(float(stage_result.elapsed_sec or 0.0), 4),
                "prompt_chars": int(stage_result.prompt_chars or 0),
                "response_chars": int(stage_result.response_chars or 0),
                "error": stage_error,
                "error_type": stage_error_type,
                "request_metrics": request_metrics,
            }
        )

    if selected_count:
        external_status = "succeeded" if llm_success_count > 0 else "fallback_only"
    elif pipeline_error:
        external_status = "failed"
    elif llm_attempt_count > 0:
        external_status = "non_executable"
    else:
        external_status = "skipped"

    return _finalize_external_provider_report({
        'enabled': True,
        'provider': provider,
        'model': model,
        'status': external_status,
        'requests': stage_requests,
        'selected_count': selected_count,
        'viable_selected_count': selected_count,
        'fallback_count': selected_count if external_status == 'fallback_only' else 0,
        'elapsed_seconds': round(llm_elapsed_seconds, 4),
        'last_error_type': last_error_type,
        'last_error': last_error,
    })
