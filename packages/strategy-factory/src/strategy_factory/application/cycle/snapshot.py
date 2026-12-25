"""Warm up data sources and collect the scoped market snapshot."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from ..run_models import StageStatus
from ..services.cycle_artifacts import with_stage_meta
from .state import CycleState

logger = logging.getLogger(__name__)


def _build_warmup_error_topn(
    warmup_result: dict[str, Any] | None,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Extract a structured top-N list of warmup task failures.

    Reads ``warmup_result["schedules"]`` (produced by
    ``run_runtime_data_warmup``) and returns at most ``limit`` entries,
    each with ``task_type / schedule_id / task_id / error_message /
    error_kind``. The shape is what ``factory_runs.summary`` and the
    console warning use; keep it stable.
    """
    if not isinstance(warmup_result, dict):
        return []
    schedules = warmup_result.get("schedules") or []
    if not isinstance(schedules, list):
        return []

    out: list[dict[str, Any]] = []
    for entry in schedules:
        if not isinstance(entry, dict):
            continue
        task = entry.get("task") if isinstance(entry.get("task"), dict) else {}
        status = str(task.get("status") or "").strip().lower()
        if status in {"completed", "success"}:
            continue

        msg = task.get("error_message")
        if not msg and isinstance(task.get("results"), dict):
            errs = task["results"].get("errors") or []
            if errs:
                msg = "; ".join(str(e) for e in errs[:3])

        # Cheap classification so dashboards can group later. Pure
        # string match — keep it conservative; the underlying message
        # itself remains the source of truth.
        msg_str = str(msg or "")
        if "脚本不存在" in msg_str or "script_missing" in msg_str:
            error_kind: str | None = "script_missing"
        elif "timeout" in msg_str.lower():
            error_kind = "timeout"
        elif msg_str:
            error_kind = "exception"
        else:
            error_kind = None

        out.append({
            "task_type": entry.get("task_type") or task.get("task_type"),
            "schedule_id": entry.get("schedule_id"),
            "task_id": task.get("task_id"),
            "error_message": (msg_str or None) and msg_str[:500],
            "error_kind": error_kind,
        })
        if len(out) >= max(1, int(limit or 5)):
            break
    return out


async def warmup(
    state: CycleState,
    run_warmup: Callable[[], Awaitable[dict[str, Any]]] | None,
) -> None:
    results = state.results
    trace_id = state.context.trace_id
    if state.context.read_only:
        warmup_result = {"status": "skipped", "ok": True, "failed": 0, "reason": "read_only"}
    elif run_warmup is not None:
        warmup_result = await run_warmup()
    else:
        warmup_result = {"status": "skipped", "ok": True, "failed": 0, "reason": "warmup_not_supported"}
    warmup_status = StageStatus.COMPLETED
    if str(warmup_result.get("status") or "").strip().lower() in {"disabled", "skipped"}:
        warmup_status = StageStatus.SKIPPED
    elif not bool(warmup_result.get("ok", True)):
        warmup_status = StageStatus.FAILED
    elif int(warmup_result.get("failed") or 0) > 0:
        warmup_status = StageStatus.PARTIAL
    results["stages"]["warmup"] = with_stage_meta(
        "warmup",
        trace_id,
        warmup_result,
        status=warmup_status,
        ok=warmup_status != StageStatus.FAILED,
        hard_failure=warmup_status == StageStatus.FAILED,
        degraded=warmup_status == StageStatus.PARTIAL,
    )

    # P0 (R3 / R9): when warmup degrades, surface a structured error
    # summary on the console and persist top-N to factory_runs.summary
    # so operators don't have to query sync_tasks to find the cause.
    if warmup_status in (StageStatus.FAILED, StageStatus.PARTIAL):
        error_topn = _build_warmup_error_topn(warmup_result, limit=5)
        results["summary"]["warmup_error_topn"] = error_topn
        results["summary"]["sync_task_failed_count"] = int(
            warmup_result.get("failed") or 0
        )
        for entry in error_topn:
            logger.warning(
                "StrategyFactory: warmup %s task=%s schedule=%s "
                "task_id=%s error=%s",
                warmup_status.value,
                entry.get("task_type") or "unknown",
                entry.get("schedule_id") or "-",
                entry.get("task_id") or "-",
                (entry.get("error_message") or "")[:200],
            )


async def collect_snapshot(
    state: CycleState,
    make_collector: Callable[[Any], Any],
    check_cancelled: Callable[[], None],
) -> None:
    context = state.context
    results = state.results
    trace_id = context.trace_id
    check_cancelled()
    collector = make_collector(context.factory_pkg)
    state.read_options = {"read_only": True} if context.read_only else {}
    snapshot = await collector.collect(context.db, **state.read_options)
    check_cancelled()
    state.snapshot = snapshot
    snapshot["factory_run_id"] = results["run_id"]
    snapshot["trace_id"] = trace_id
    snapshot["factory_execution_mode"] = context.execution_mode
    snapshot["execution_mode"] = context.execution_mode
    snapshot["factory_engine_version"] = context.engine_version
    target_codes = [
        str(code or "").strip()
        for code in list(getattr(context, "target_codes", []) or [])
        if str(code or "").strip()
    ]
    if target_codes:
        snapshot["candidate_codes"] = list(target_codes)
        snapshot["target_codes"] = list(target_codes)
        snapshot["requested_target_codes"] = list(target_codes)
        snapshot["target_scope"] = {
            "mode": "explicit",
            "source": "factory_run_context",
            "codes": list(target_codes),
            "count": len(target_codes),
        }
    # P2-D：将调度器累积的 family 历史表现注入 snapshot
    _family_feedback = dict(context.family_gate_feedback)
    if _family_feedback:
        snapshot["family_gate_feedback"] = _family_feedback
    results["snapshot_summary"] = {
        "date": snapshot.get("date"),
        "fear_greed": snapshot.get("fear_greed_index"),
        "fear_greed_index": snapshot.get("fear_greed_index"),
        "fg_level": snapshot.get("fg_level"),
        "listed_count": snapshot.get("listed_count", 0),
        "incubating_count": snapshot.get("incubating_count", 0),
        "degraded": bool(snapshot.get("degraded")),
        "completion_ratio": (snapshot.get("completeness") or {}).get("completion_ratio", 1.0),
        "missing_sources": (snapshot.get("completeness") or {}).get("missing_sources") or [],
        "optional_unavailable_sources": (
            (snapshot.get("completeness") or {}).get("optional_unavailable_sources") or []
        ),
        "failure_reason_count": len(snapshot.get("failure_reasons") or []),
        "target_scope": dict(snapshot.get("target_scope") or {}),
    }
    results["stages"]["collect"] = with_stage_meta(
        "collect",
        trace_id,
        {
            **results["snapshot_summary"],
            "completeness": snapshot.get("completeness") or {},
        },
        status=StageStatus.PARTIAL if bool(snapshot.get("degraded")) else StageStatus.COMPLETED,
    )
