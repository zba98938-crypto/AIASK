"""Readiness authority and reasons for stopping before candidate generation."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from ...domain.constants import is_factory_readiness_hard_block_enabled, resolve_event_runtime_mode
from ..run_models import FactoryRunStatus, StageStatus
from ..services.cycle_artifacts import with_stage_meta
from ..services.readiness_service import READINESS_CONTRACT_VERSION, build_readiness_authority
from .state import CycleState


def resolve_readiness_stage_status(readiness: dict[str, Any]) -> StageStatus:
    if not bool(readiness.get("can_proceed")):
        return StageStatus.FAILED
    critical_blockers = [
        str(item or "").strip()
        for item in list(readiness.get("critical_blockers") or [])
        if str(item or "").strip()
    ]
    soft_blockers = [
        str(item or "").strip()
        for item in list(readiness.get("blockers") or [])
        if str(item or "").strip()
    ]
    if critical_blockers or soft_blockers:
        return StageStatus.PARTIAL
    return StageStatus.COMPLETED


def assess_readiness(
    state: CycleState,
    evaluate: Callable[[dict[str, Any], dict[str, Any] | None], dict[str, Any]],
    resolve_status: Callable[[dict[str, Any]], StageStatus] = resolve_readiness_stage_status,
) -> dict[str, Any]:
    results = state.results
    snapshot = state.snapshot
    trace_id = state.context.trace_id
    readiness = evaluate(snapshot, snapshot.get("factor_research"))
    factor_stage = dict(results.get("stages", {}).get("factor_research") or {})
    if bool(factor_stage.get("hard_failure")):
        reason = "factor_research_hard_failure"
        blockers = list(readiness.get("blockers") or [])
        critical_blockers = list(readiness.get("critical_blockers") or [])
        if reason not in blockers:
            blockers.append(reason)
        if reason not in critical_blockers:
            critical_blockers.append(reason)
        authority = build_readiness_authority(
            can_proceed=False,
            hard_gate_enabled=True,
            blocking_reason_codes=blockers,
            critical_blocking_reason_codes=critical_blockers,
            warning_reason_codes=list(readiness.get("warnings") or []),
            skip_reason=reason,
            blocking_stage="factor_research",
        )
        readiness.update(authority)
        readiness.update(
            {
                "can_proceed": False,
                "blockers": blockers,
                "blocker_count": len(blockers),
                "critical_blockers": critical_blockers,
                "critical_blocker_count": len(critical_blockers),
                "skip_reason": reason,
            }
        )
    snapshot["factory_readiness"] = readiness
    readiness_status = resolve_status(readiness)
    results["stages"]["readiness"] = with_stage_meta(
        "readiness",
        trace_id,
        readiness,
        status=readiness_status,
        ok=readiness_status != StageStatus.FAILED,
        hard_failure=False,
        degraded=readiness_status == StageStatus.PARTIAL,
    )
    return readiness


def mark_runtime_disabled(state: CycleState, now: Callable[[], datetime]) -> None:
    results = state.results
    trace_id = state.context.trace_id
    readiness_authority = build_readiness_authority(
        can_proceed=False,
        hard_gate_enabled=is_factory_readiness_hard_block_enabled(),
        blocking_reason_codes=["runtime_disabled"],
        critical_blocking_reason_codes=["runtime_disabled"],
        skip_reason="runtime_disabled",
    )
    results["status"] = FactoryRunStatus.SKIPPED.value
    results["completed_at"] = now().isoformat()
    results["elapsed_seconds"] = 0.0
    results["stages"]["readiness"] = with_stage_meta(
        "readiness",
        trace_id,
        {
            "readiness_contract_version": READINESS_CONTRACT_VERSION,
            "runtime_enabled": False,
            "event_runtime_mode": resolve_event_runtime_mode(),
            "hard_block_enabled": is_factory_readiness_hard_block_enabled(),
            "readiness_score": 0.0,
            "can_proceed": False,
            "warnings": [],
            "warning_count": 0,
            "blockers": ["runtime_disabled"],
            "blocker_count": 1,
            "critical_blockers": ["runtime_disabled"],
            "critical_blocker_count": 1,
            "authority": readiness_authority,
            "authority_contract_version": readiness_authority.get("authority_contract_version"),
            "decision": readiness_authority.get("decision"),
            "blocked": readiness_authority.get("blocked"),
            "hard_gate": readiness_authority.get("hard_gate"),
            "gate_mode": readiness_authority.get("gate_mode"),
            "blocking_stage": readiness_authority.get("blocking_stage"),
            "blocking_reason_codes": list(
                readiness_authority.get("blocking_reason_codes") or []
            ),
            "effective_blocking_reason_codes": list(
                readiness_authority.get("effective_blocking_reason_codes") or []
            ),
            "raw_blocking_reason_codes": list(
                readiness_authority.get("raw_blocking_reason_codes") or []
            ),
            "blocking_reason_codes_source": readiness_authority.get(
                "blocking_reason_codes_source"
            ),
            "critical_blocking_reason_codes": list(
                readiness_authority.get("critical_blocking_reason_codes") or []
            ),
            "skip_reason": readiness_authority.get("skip_reason"),
        },
        status=StageStatus.SKIPPED,
        ok=True,
        skip_reason="runtime_disabled",
    )
    results["summary"] = {
        "trace_id": trace_id,
        "runtime_enabled": False,
        "event_runtime_mode": resolve_event_runtime_mode(),
        "factory_readiness_contract_version": READINESS_CONTRACT_VERSION,
        "factory_readiness_authority_version": readiness_authority.get(
            "authority_contract_version"
        ),
        "factory_readiness_decision": readiness_authority.get("decision"),
        "factory_readiness_hard_gate": readiness_authority.get("hard_gate"),
        "factory_readiness_blocking_stage": readiness_authority.get("blocking_stage"),
        "factory_readiness_effective_blocking_reason_codes": list(
            readiness_authority.get("effective_blocking_reason_codes") or []
        ),
        "factory_readiness_blocking_reason_codes": list(
            readiness_authority.get("effective_blocking_reason_codes") or []
        ),
        "factory_readiness_raw_blocking_reason_codes": list(
            readiness_authority.get("blocking_reason_codes") or []
        ),
        "factory_readiness_blocking_reason_codes_source": readiness_authority.get(
            "blocking_reason_codes_source"
        ),
        "factory_readiness_critical_blocking_reason_codes": list(
            readiness_authority.get("critical_blocking_reason_codes") or []
        ),
        "factory_readiness_score": 0.0,
        "factory_readiness_can_proceed": False,
        "factory_readiness_blocker_count": 1,
        "factory_readiness_warning_count": 0,
        "skip_reason": readiness_authority.get("skip_reason"),
        "elapsed_seconds": 0.0,
    }


def mark_readiness_denied(
    state: CycleState,
    readiness: dict[str, Any],
    now: Callable[[], datetime],
) -> None:
    results = state.results
    trace_id = state.context.trace_id
    snapshot = state.snapshot
    elapsed = (now() - state.context.start).total_seconds()
    factor_research_summary = dict((snapshot.get("factor_research") or {}).get("summary") or {})
    factor_refresh_summary = dict((snapshot.get("factor_research") or {}).get("freshness_repair") or {})
    results["status"] = FactoryRunStatus.SKIPPED.value
    results["completed_at"] = now().isoformat()
    results["elapsed_seconds"] = round(elapsed, 1)
    results["summary"] = {
        "trace_id": trace_id,
        "runtime_enabled": bool(readiness.get("runtime_enabled")),
        "event_runtime_mode": readiness.get("event_runtime_mode"),
        "factory_readiness_contract_version": readiness.get("readiness_contract_version"),
        "factory_readiness_authority_version": readiness.get(
            "authority_contract_version"
        ),
        "factory_readiness_decision": readiness.get("decision"),
        "factory_readiness_hard_gate": readiness.get("hard_gate"),
        "factory_readiness_blocking_stage": readiness.get("blocking_stage"),
        "factory_readiness_effective_blocking_reason_codes": list(
            readiness.get("effective_blocking_reason_codes") or []
        ),
        "factory_readiness_blocking_reason_codes": list(
            readiness.get("effective_blocking_reason_codes") or []
        ),
        "factory_readiness_raw_blocking_reason_codes": list(
            readiness.get("blocking_reason_codes") or []
        ),
        "factory_readiness_blocking_reason_codes_source": readiness.get(
            "blocking_reason_codes_source"
        ),
        "factory_readiness_critical_blocking_reason_codes": list(
            readiness.get("critical_blocking_reason_codes") or []
        ),
        "factory_readiness_score": readiness.get("readiness_score"),
        "factory_readiness_can_proceed": False,
        "factory_readiness_blocker_count": readiness.get("blocker_count", 0),
        "factory_readiness_warning_count": readiness.get("warning_count", 0),
        "factor_source_mode": readiness.get("factor_source_mode"),
        "governed_candidate_pool_active": bool(readiness.get("governed_candidate_pool_active")),
        "governed_candidate_pool_runtime_state": readiness.get("governed_candidate_pool_runtime_state"),
        "active_candidate_count": int(readiness.get("active_candidate_count") or 0),
        "governed_source_candidate_count": int(readiness.get("governed_source_candidate_count") or 0),
        "governed_blocked_candidate_count": int(readiness.get("governed_blocked_candidate_count") or 0),
        "governed_blocked_ratio": readiness.get("governed_blocked_ratio"),
        "governed_pending_candidate_count": int(
            readiness.get("governed_pending_candidate_count") or 0
        ),
        "governed_pending_ratio": readiness.get("governed_pending_ratio"),
        "governed_freshness_days": readiness.get("governed_freshness_days"),
        "scheduler_recent_success": bool(readiness.get("scheduler_recent_success")),
        "scheduler_llm_validation_status": readiness.get("scheduler_llm_validation_status"),
        "factor_llm_provider_enabled": factor_research_summary.get("factor_llm_provider_enabled"),
        "factor_llm_provider_ready": factor_research_summary.get("factor_llm_provider_ready"),
        "factor_llm_provider_health_status": factor_research_summary.get("factor_llm_provider_health_status"),
        "factor_llm_provider_rebuild_count": factor_research_summary.get("factor_llm_provider_rebuild_count"),
        "factor_llm_provider_last_error_type": factor_research_summary.get("factor_llm_provider_last_error_type"),
        "factor_research_stale": bool(factor_research_summary.get("stale")),
        "factor_research_degraded": bool((snapshot.get("factor_research") or {}).get("degraded")),
        "factor_research_refresh_attempted": bool(factor_refresh_summary.get("refresh_attempted")),
        "factor_research_refresh_status": factor_refresh_summary.get("refresh_status"),
        "factor_research_refresh_trigger": factor_refresh_summary.get("refresh_trigger"),
        "governed_exclusion_reason_counts": dict(readiness.get("governed_exclusion_reason_counts") or {}),
        "governed_blocking_reason_counts": dict(
            readiness.get("governed_blocking_reason_counts") or {}
        ),
        "governed_pending_reason_counts": dict(
            readiness.get("governed_pending_reason_counts") or {}
        ),
        "governed_risk_counts": dict(readiness.get("governed_risk_counts") or {}),
        "skip_reason": readiness.get("skip_reason") or "readiness_blocked",
        "elapsed_seconds": round(elapsed, 1),
    }
