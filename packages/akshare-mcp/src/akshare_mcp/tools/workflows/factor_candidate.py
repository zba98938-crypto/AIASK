"""Generate and validate factor candidates within the workflow deadline."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ...services.lineage_tracker import LineageContext
from ...utils import normalize_code
from ..manager_protocol import fail_with_meta, ok_with_meta
from ..managers.quant_manager import quant_manager
from ..pit_middleware import build_pit_meta_simple
from ._shared import _collect_failed_steps, _meta_quality, _response_data, _safe_float, _step

logger = logging.getLogger(__name__)


def _normalize_codes(code: str | None = None, codes: list[str] | None = None) -> list[str]:
    values = list(codes or [])
    if code:
        values.append(code)
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in values:
        token = normalize_code(str(raw or ""))
        if not token or token in seen:
            continue
        seen.add(token)
        normalized.append(token)
    return normalized


def _nested_dict(value: Any, key: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    nested = value.get(key)
    return dict(nested) if isinstance(nested, dict) else {}


def _normalize_registry_status(registry_stage: Any) -> str:
    stage = str(registry_stage or "").strip().lower()
    if stage in {"governed", "challenger", "champion"}:
        return "active"
    if stage == "retired":
        return "retired"
    if stage in {"draft", "validated"}:
        return "candidate"
    return "unregistered"


def _derive_registry_status(
    *,
    generation_data: dict[str, Any],
    validation_data: dict[str, Any],
    registry_item: dict[str, Any],
) -> str:
    candidate_resolution = _nested_dict(validation_data, "candidate_resolution")
    rating = _nested_dict(validation_data, "rating")
    governance = _nested_dict(validation_data, "governance")
    rating_governance = _nested_dict(rating, "governance")
    registry_lineage = _nested_dict(registry_item, "lineage")

    for stage in (
        registry_item.get("registry_stage"),
        _nested_dict(registry_item, "governance").get("registry_stage"),
        governance.get("registry_stage"),
        rating_governance.get("registry_stage"),
        validation_data.get("registry_stage"),
        candidate_resolution.get("registry_stage"),
    ):
        normalized = _normalize_registry_status(stage)
        if normalized != "unregistered":
            return normalized

    if registry_item or validation_data or generation_data:
        return "candidate"
    return "unregistered"


def _extract_existing_factor_pool(
    *,
    registry_pool_data: dict[str, Any],
    registry_active_pool_data: dict[str, Any],
    exclude_artifact_id: str | None = None,
) -> list[str]:
    exclude_id = str(exclude_artifact_id or "").strip()
    values: list[str] = []
    seen: set[str] = set()

    for item in list(registry_pool_data.get("items") or []):
        if not isinstance(item, dict):
            continue
        if exclude_id and str(item.get("artifact_id") or "").strip() == exclude_id:
            continue
        candidate = _nested_dict(item, "candidate")
        descriptor = (
            str(candidate.get("expression_dsl") or "").strip()
            or " ".join(
                part
                for part in (
                    str(candidate.get("family") or "").strip(),
                    str(candidate.get("name") or "").strip(),
                )
                if part
            ).strip()
        )
        if descriptor and descriptor not in seen:
            seen.add(descriptor)
            values.append(descriptor)

    if values:
        return values

    active_pool = _nested_dict(registry_active_pool_data, "active_pool")
    for item in list(active_pool.get("top_candidates") or []):
        if not isinstance(item, dict):
            continue
        if exclude_id and str(item.get("artifact_id") or "").strip() == exclude_id:
            continue
        descriptor = " ".join(
            part
            for part in (
                str(item.get("family") or "").strip(),
                str(item.get("name") or "").strip(),
            )
            if part
        ).strip()
        if descriptor and descriptor not in seen:
            seen.add(descriptor)
            values.append(descriptor)
    return values


def _resolve_memory_record_id(
    *,
    validation_data: dict[str, Any],
    registry_item: dict[str, Any],
) -> str | None:
    validation_lineage = _nested_dict(validation_data, "lineage")
    memory_record = _nested_dict(validation_data, "memory_record")
    registry_lineage = _nested_dict(registry_item, "lineage")
    for value in (
        memory_record.get("artifact_id"),
        validation_lineage.get("memory_record_id"),
        registry_item.get("memory_record_id"),
        registry_lineage.get("memory_record_id"),
    ):
        token = str(value or "").strip()
        if token:
            return token
    return None


def _extract_rank_ic_history(validation_data: dict[str, Any]) -> list[float]:
    factor_validation_report = _nested_dict(validation_data, "factor_validation_report")
    cross_section = _nested_dict(factor_validation_report, "cross_section")
    history: list[float] = []
    for row in list(cross_section.get("dates") or []):
        if not isinstance(row, dict):
            continue
        rank_ic = _safe_float(row.get("rank_ic"))
        if rank_ic is None:
            continue
        history.append(rank_ic)
    return history


def _derive_decay_monitor_status(
    *,
    validation_data: dict[str, Any],
    memory_item: dict[str, Any],
) -> str:
    runtime_feedback = [
        dict(item)
        for item in list(memory_item.get("runtime_feedback") or [])
        if isinstance(item, dict)
    ]
    latest_feedback = runtime_feedback[0] if runtime_feedback else {}
    latest_recommended_action = str(
        latest_feedback.get("recommended_action")
        or memory_item.get("last_feedback_recommended_action")
        or ""
    ).strip().lower()
    memory_status = str(memory_item.get("status") or "").strip().lower()

    decay_detected = bool(latest_feedback.get("decay_detected"))
    regime_shift_detected = bool(latest_feedback.get("regime_shift_detected"))
    if decay_detected or regime_shift_detected:
        if latest_recommended_action in {"deprecate", "retire", "retired", "replace"}:
            return "decayed"
        return "decaying"
    if memory_status == "degraded":
        if latest_recommended_action in {"deprecate", "retire", "retired", "replace"}:
            return "decayed"
        return "decaying"
    if runtime_feedback:
        return "stable"

    ic_history = _extract_rank_ic_history(validation_data)
    if len(ic_history) >= 4:
        try:
            from ...services.governance_monitor import check_factor_decay

            decay_report = check_factor_decay("factor_candidate", ic_history)
            decay_status = str(decay_report.get("decay_status") or "").strip().lower()
            if decay_status in {"stable", "decaying", "decayed"}:
                return decay_status
        except Exception as _swallowed:
            logger.warning("factor decay check failed: %s: %s", type(_swallowed).__name__, _swallowed)
            pass

    return "not_monitored"


def _budget_fail_response(
    *,
    step: str,
    message: str,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "success": False,
        "error": message,
        "data": {"step": step, "degraded": True},
    }
    if timeout_sec is not None:
        safe_timeout = _safe_float(timeout_sec)
        payload["data"]["timeout_sec"] = round(safe_timeout if safe_timeout is not None else 0.0, 3)
    return payload


async def _run_workflow_stage(
    *,
    step: str,
    coro: Any,
    deadline: float,
    stage_timeout: float,
) -> dict[str, Any]:
    remaining = deadline - time.perf_counter()
    if remaining <= 0.5:
        return _budget_fail_response(step=step, message="workflow_budget_exhausted", timeout_sec=0.0)

    safe_stage_timeout = _safe_float(stage_timeout)
    timeout_sec = max(0.5, min(safe_stage_timeout if safe_stage_timeout is not None else remaining, remaining))
    try:
        return await asyncio.wait_for(coro, timeout=timeout_sec)
    except asyncio.TimeoutError:
        return _budget_fail_response(step=step, message=f"timeout>{timeout_sec:.1f}s", timeout_sec=timeout_sec)
    except Exception as exc:
        return _budget_fail_response(step=step, message=f"{type(exc).__name__}: {exc}", timeout_sec=timeout_sec)


async def factor_candidate_workflow(
    task: str = "pipeline",
    code: str | None = None,
    codes: list[str] | None = None,
    artifact_id: str | None = None,
    candidate_index: int = 0,
    candidate_count: int = 6,
    lookback_bars: int | None = None,
    horizon_days: int | None = None,
    max_dates: int | None = None,
    allow_fallback: bool = True,
    persist_artifact: bool = True,
    write_memory: bool = True,
    run_scheduler_now: bool = False,
    idempotency_key: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    workflow_deadline = started_at + 38.0
    workflow_task = str(task or "pipeline").strip().lower()
    normalized_codes = _normalize_codes(code=code, codes=codes) or ["600519"]
    steps: list[dict[str, Any]] = []
    source_chain = ["workflow.factor_candidate", "manager.quant_manager"]
    lineage_ctx = LineageContext.create(
        "factor_candidate_workflow",
        security_codes=list(normalized_codes),
    )
    try:
        generation_response: dict[str, Any] | None = None
        validation_response: dict[str, Any] | None = None
        registry_response: dict[str, Any] | None = None
        registry_pool_response: dict[str, Any] | None = None
        registry_item_response: dict[str, Any] | None = None
        memory_response: dict[str, Any] | None = None
        memory_item_response: dict[str, Any] | None = None

        if workflow_task in {"pipeline", "generate"}:
            generation_response = await _run_workflow_stage(
                step="quant_manager.llm_factor_mining",
                deadline=workflow_deadline,
                stage_timeout=12.0,
                coro=quant_manager(
                    action="llm_factor_mining",
                    params={
                        "codes": normalized_codes,
                        "artifact_id": artifact_id,
                        "candidate_count": max(1, min(int(candidate_count or 6), 24)),
                        "lookback_bars": int(lookback_bars) if lookback_bars is not None else None,
                        "allow_fallback": bool(allow_fallback),
                        "workflow_fast_mode": True,
                        "startup_warmup": False,
                        "explain": False,
                        "persist_artifact": bool(persist_artifact),
                    },
                ),
            )
            steps.append(_step("quant_manager.llm_factor_mining", generation_response))
            gen_artifact_id = _response_data(generation_response).get("artifact_id")
            if gen_artifact_id:
                lineage_ctx.set_artifact(str(gen_artifact_id))
                lineage_ctx.extra["generation_artifact_id"] = str(gen_artifact_id)

        resolved_artifact_id = str(
            artifact_id
            or lineage_ctx.artifact_id
            or ""
        ).strip() or None

        if workflow_task in {"pipeline", "validate"} and resolved_artifact_id:
            validation_response = await _run_workflow_stage(
                step="quant_manager.validate_factor_candidate",
                deadline=workflow_deadline,
                stage_timeout=10.0,
                coro=quant_manager(
                    action="validate_factor_candidate",
                    params={
                        "artifact_id": resolved_artifact_id,
                        "candidate_index": max(0, int(candidate_index or 0)),
                        "codes": normalized_codes,
                        "lookback_bars": int(lookback_bars) if lookback_bars is not None else None,
                        "horizon_days": int(horizon_days) if horizon_days is not None else None,
                        "max_dates": int(max_dates) if max_dates is not None else None,
                        "persist_artifact": bool(persist_artifact),
                        "write_memory": bool(write_memory),
                    },
                ),
            )
            steps.append(_step("quant_manager.validate_factor_candidate", validation_response))
            val_artifact_id = _response_data(validation_response).get("artifact_id")
            if val_artifact_id:
                resolved_artifact_id = str(val_artifact_id)
                lineage_ctx.set_validation(str(val_artifact_id))
                lineage_ctx.extra["validation_artifact_id"] = str(val_artifact_id)

        if workflow_task in {"pipeline", "registry_review"}:
            registry_response = await _run_workflow_stage(
                step="quant_manager.factor_candidate_registry",
                deadline=workflow_deadline,
                stage_timeout=3.0,
                coro=quant_manager(
                    action="factor_candidate_registry",
                    params={
                        "op": "active_pool",
                        "artifact_id": resolved_artifact_id,
                        "codes": normalized_codes,
                        "limit": 20,
                    },
                ),
            )
            steps.append(_step("quant_manager.factor_candidate_registry", registry_response))

            registry_pool_response = await _run_workflow_stage(
                step="quant_manager.factor_candidate_registry.list",
                deadline=workflow_deadline,
                stage_timeout=3.0,
                coro=quant_manager(
                    action="factor_candidate_registry",
                    params={
                        "op": "list",
                        "codes": normalized_codes,
                        "limit": 20,
                        "only_active": True,
                    },
                ),
            )
            steps.append(_step("quant_manager.factor_candidate_registry.list", registry_pool_response))

            if resolved_artifact_id:
                registry_item_response = await _run_workflow_stage(
                    step="quant_manager.factor_candidate_registry.get",
                    deadline=workflow_deadline,
                    stage_timeout=3.0,
                    coro=quant_manager(
                        action="factor_candidate_registry",
                        params={
                            "op": "get",
                            "artifact_id": resolved_artifact_id,
                        },
                    ),
                )
                steps.append(_step("quant_manager.factor_candidate_registry.get", registry_item_response))

            memory_response = await _run_workflow_stage(
                step="quant_manager.factor_research_memory",
                deadline=workflow_deadline,
                stage_timeout=3.0,
                coro=quant_manager(
                    action="factor_research_memory",
                    params={
                        "op": "stats",
                        "artifact_id": resolved_artifact_id,
                        "codes": normalized_codes,
                        "limit": 20,
                    },
                ),
            )
            steps.append(_step("quant_manager.factor_research_memory", memory_response))

            memory_record_id = _resolve_memory_record_id(
                validation_data=_response_data(validation_response),
                registry_item=_nested_dict(_response_data(registry_item_response), "item"),
            )
            if memory_record_id:
                memory_item_response = await _run_workflow_stage(
                    step="quant_manager.factor_research_memory.get",
                    deadline=workflow_deadline,
                    stage_timeout=3.0,
                    coro=quant_manager(
                        action="factor_research_memory",
                        params={
                            "op": "get",
                            "artifact_id": memory_record_id,
                        },
                    ),
                )
                steps.append(_step("quant_manager.factor_research_memory.get", memory_item_response))

        scheduler_response = await _run_workflow_stage(
            step="quant_manager.scheduler_status",
            deadline=workflow_deadline,
            stage_timeout=2.0,
            coro=quant_manager(action="scheduler_status", params={}),
        )
        steps.append(_step("quant_manager.scheduler_status", scheduler_response))
        if run_scheduler_now:
            scheduler_run_response = await _run_workflow_stage(
                step="quant_manager.scheduler_run_now",
                deadline=workflow_deadline,
                stage_timeout=2.0,
                coro=quant_manager(action="scheduler_run_now", params={}),
            )
            steps.append(_step("quant_manager.scheduler_run_now", scheduler_run_response))

        failed_steps = _collect_failed_steps(steps)
        degraded = bool(failed_steps) or bool(
            _response_data(generation_response).get("fallback_used")
        )

        # P1-4: Factor enrichment
        factor_enrichment_payload: dict[str, Any] | None = None
        try:
            from ...services.factor_enrichment import build_factor_enrichment

            gen_data = _response_data(generation_response)
            expression = gen_data.get("expression") or gen_data.get("factor_expression") or ""
            hypothesis = gen_data.get("hypothesis") or gen_data.get("description") or ""
            val_data = _response_data(validation_response) if validation_response else {}
            registry_item = _nested_dict(_response_data(registry_item_response), "item")
            memory_item = (
                _nested_dict(_response_data(memory_item_response), "item")
                or _nested_dict(val_data, "memory_record")
            )
            existing_pool = _extract_existing_factor_pool(
                registry_pool_data=_response_data(registry_pool_response),
                registry_active_pool_data=_response_data(registry_response),
                exclude_artifact_id=resolved_artifact_id,
            )
            enrichment = build_factor_enrichment(
                expression=str(expression),
                hypothesis=str(hypothesis) if hypothesis else None,
                existing_pool=existing_pool or None,
                category=gen_data.get("category"),
                validation_result=val_data if val_data else None,
                registry_status=_derive_registry_status(
                    generation_data=gen_data,
                    validation_data=val_data,
                    registry_item=registry_item,
                ),
                decay_monitor_status=_derive_decay_monitor_status(
                    validation_data=val_data,
                    memory_item=memory_item,
                ),
            )
            factor_enrichment_payload = enrichment.to_dict()
        except Exception as _swallowed:
            logger.warning("factor enrichment failed: %s: %s", type(_swallowed).__name__, _swallowed)
            pass

        result_payload: dict[str, Any] = {
            "workflow": "factor_candidate_workflow",
            "task": workflow_task,
            "codes": normalized_codes,
            "steps": steps,
            "summary": {
                "artifact_id": resolved_artifact_id,
                "failed_steps": failed_steps,
                "fallback_used": bool(_response_data(generation_response).get("fallback_used")),
                "generation_mode": _response_data(generation_response).get("generation_mode"),
            },
        }
        if factor_enrichment_payload:
            result_payload["factor_enrichment"] = factor_enrichment_payload

        completed_stages = [s["step"] for s in steps if s.get("success")]
        result_payload["workflow_stage"] = {
            "completed_stages": completed_stages,
            "last_completed_stage": completed_stages[-1] if completed_stages else None,
            "recoverable": True,
            "resume_hint": (
                "validate" if workflow_task == "pipeline" and generation_response and not validation_response
                else None
            ),
            "resume_artifact_id": (
                str(_response_data(generation_response).get("artifact_id") or "").strip() or None
                if generation_response and not validation_response
                else None
            ),
        }
        return ok_with_meta(
            result_payload,
            tool_name="factor_candidate_workflow",
            action=workflow_task,
            started_at=started_at,
            source_chain=source_chain,
            extra_meta={
                "quality": _meta_quality(
                    workflow_name="factor_candidate_workflow",
                    steps=steps,
                    extra={"fallback_used": bool(_response_data(generation_response).get("fallback_used"))},
                ),
                "side_effect": {
                    "level": "stateful" if (persist_artifact or write_memory or run_scheduler_now) else "read_only",
                    "target": "quant_manager",
                    "confirmation_required": False,
                    "idempotent": False,
                },
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage_ctx.to_meta(),
                "idempotency_key": idempotency_key,
                "degraded": degraded,
            },
        )
    except Exception as exc:
        completed_stages = [s["step"] for s in steps if s.get("success")]
        return fail_with_meta(
            str(exc),
            tool_name="factor_candidate_workflow",
            action=workflow_task,
            started_at=started_at,
            source_chain=source_chain,
            error_code="INTERNAL_ERROR",
            extra_meta={
                "quality": {"status": "failed", "workflow": "factor_candidate_workflow"},
                "side_effect": {"level": "stateful", "target": "quant_manager", "confirmation_required": False},
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage_ctx.to_meta(),
                "idempotency_key": idempotency_key,
                "degraded": True,
                "workflow_stage": {
                    "completed_stages": completed_stages,
                    "last_completed_stage": completed_stages[-1] if completed_stages else None,
                    "recoverable": True,
                    "failed_at": "factor_candidate_workflow",
                },
            },
        )
