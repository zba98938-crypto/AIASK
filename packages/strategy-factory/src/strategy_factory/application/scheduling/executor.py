"""Run research tasks with explicit provider and concurrency limits."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from typing import Any, Callable, Dict, List

from ...contracts.research_plane_contract import (
    build_candidate_artifact,
    build_research_evidence_artifact,
    build_task_artifact,
)
from .._autonomy_task_executor import AutonomyTaskExecutionContext, execute_autonomy_task
from .._autonomy_stage_summary import build_autonomy_stage_summary
from .._autonomy_stage_artifacts import attach_autonomy_stage_artifacts
from .._budget_feedback import summarize_task_feedback_controls
from ..runtime import _call_optional_async
from ..services.cycle_artifacts import record_persistence_failure
from ..utils import _extract_event_context
from . import diagnostics
from .planner import DispatchPlan
from .policy import ProviderCapacity, ResearchLimits, provider_health

logger = logging.getLogger(__name__)


class ResearchTaskTimeoutKind:
    EXTERNAL_LLM = "external_llm_timeout"
    PIPELINE_STAGE = "pipeline_stage_timeout"
    BULK_RESEARCH = "bulk_research_timeout"


def _classify_research_task_timeout_kind(
    task: dict[str, Any] | None,
    *,
    base_timeout_sec: float,
    effective_timeout_sec: float | None,
) -> str:
    """Pick a ResearchTaskTimeoutKind based on the task and the actual
    timeout budget that fired.

    Heuristic (kept conservative — see design.md E4):
      - If the task is a bulk_stock_matrix task, classify as BULK_RESEARCH.
      - Else if the effective timeout matches the bulk timeout cap (>= 240s
        as a soft signal), still classify as BULK_RESEARCH.
      - Else if the effective timeout matches the external LLM cap
        (typically 120s), classify as EXTERNAL_LLM.
      - Else default to PIPELINE_STAGE.
    """
    payload = dict(task or {})
    task_source = str(payload.get("task_source") or "").strip().lower()
    if task_source == "bulk_stock_matrix":
        return ResearchTaskTimeoutKind.BULK_RESEARCH

    eff = float(effective_timeout_sec or 0.0)
    base = float(base_timeout_sec or 0.0)

    # The bulk timeout cap is typically >= 240s; if the effective timeout
    # is close to that, treat it as bulk.
    if eff >= 240.0 and eff > base:
        return ResearchTaskTimeoutKind.BULK_RESEARCH

    # External LLM cap is typically <= 180s. If the effective timeout
    # equals (or is bound by) the external cap and the task uses external
    # LLM, classify as EXTERNAL_LLM.
    if not bool(payload.get("disable_external_llm")) and eff <= 180.0 and (eff < base if base > 0 else True):
        return ResearchTaskTimeoutKind.EXTERNAL_LLM

    return ResearchTaskTimeoutKind.PIPELINE_STAGE


async def _prepare_shared_generation_context(autonomy_gateway, db, snapshot: dict[str, Any]) -> bool:
    autonomy_target = getattr(autonomy_gateway, "raw", autonomy_gateway)
    generation_service = getattr(autonomy_target, "generation_service", None)
    builder = getattr(generation_service, "build_shared_generation_context", None)
    if not callable(builder):
        return False
    try:
        snapshot["_shared_generation_context"] = await _call_optional_async(
            generation_service,
            "build_shared_generation_context",
            db,
            snapshot=snapshot,
            default={},
        )
        return bool(snapshot.get("_shared_generation_context"))
    except Exception as exc:
        logger.warning("StrategyFactory: shared generation context preload failed: %s", exc)
        return False


async def generate_for_research_task(
    autonomy_gateway: Any,
    gateway_db: Any,
    snapshot: dict,
    task: dict,
    *,
    limits: ResearchLimits,
    capacity: ProviderCapacity,
) -> dict:
    effective_task = dict(task or {})
    health = provider_health(autonomy_gateway)
    if health.get("scheduler_should_disable"):
        effective_task["disable_external_llm"] = True
        effective_task["external_llm_skip_reason"] = health.get("scheduler_skip_reason") or "provider_health_blocked"
    limit = max(
        1,
        min(int(effective_task.get("generation_limit") or limits.candidates_per_task), limits.task_hard_cap),
    )
    source = f"strategy_factory:{effective_task.get('opportunity_type') or 'general'}"
    task_id = str(effective_task.get("task_id") or effective_task.get("task_key") or source).strip() or source
    base_timeout_sec = limits.task_timeout

    initial_timeout_sec = limits.timeout(capacity, effective_task)
    try:
        return await asyncio.wait_for(
            autonomy_gateway.generate_factory_candidates(
                gateway_db,
                snapshot,
                limit=limit,
                research_task=effective_task,
                source=source,
            ),
            timeout=initial_timeout_sec,
        )
    except asyncio.TimeoutError:
        # P3 (R7.3): classify the timeout source so dashboards can
        # tell apart external LLM gateway timeouts (network) from
        # pipeline-stage timeouts (LLM responded but a stage took
        # too long) from bulk-research timeouts (long-tail bulk
        # task hit the bulk timeout cap).
        timeout_kind = _classify_research_task_timeout_kind(
            effective_task,
            base_timeout_sec=base_timeout_sec,
            effective_timeout_sec=initial_timeout_sec,
        )
        logger.warning(
            "StrategyFactory: research task %s timed out after %.1fs "
            "(kind=%s); skipping generation without local fallback",
            task_id,
            float(initial_timeout_sec or 0.0),
            timeout_kind,
        )
        timeout_lifecycle = {
            "state": "skipped",
            "current_phase": "generating",
            "failed_phase": None,
            "terminal_phase": "skipped_timeout",
            "phase_order": ["prepare", "generate", "review", "complete"],
            "phase_status_counts": {"skipped": 1},
            "completed_phase_count": 0,
            "event_count": 1,
            "events": [
                {
                    "phase": "generating",
                    "status": "skipped",
                    "reason": "ResearchTaskTimeout",
                    "timeout_sec": round(float(initial_timeout_sec or 0.0), 4),
                }
            ],
        }
        return {
            "status": "skipped_timeout",
            "generated_count": 0,
            "reviewed_count": 0,
            "generation": {"count": 0, "candidates": []},
            "candidates": [],
            "experiments": [],
            "llm_generation": {
                "requested_limit": limit,
                "selected_count": 0,
                "research_task": dict(effective_task),
                "task_timeout_skip": True,
                "task_timeout_sec": round(float(initial_timeout_sec or 0.0), 4),
                "task_timeout_policy": "skip_without_local_fallback",
                "task_timeout_kind": timeout_kind,
                "requeue_recommended": True,
                "external_provider": {
                    "enabled": bool(not effective_task.get("disable_external_llm")),
                    "status": "skipped_timeout",
                    "requests": [],
                    "selected_count": 0,
                    "viable_selected_count": 0,
                    "fallback_count": 0,
                    "last_error_type": "ResearchTaskTimeout",
                    "last_error": f"research task {task_id} exceeded {initial_timeout_sec:g}s",
                    "elapsed_seconds": round(float(initial_timeout_sec or 0.0), 4),
                },
            },
            "lifecycle": timeout_lifecycle,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskExecutor:
    """Execute the planner's batch under bounded concurrency and stage timeouts."""

    autonomy_gateway: Any
    gateway_db: Any
    lifecycle: Any
    limits: ResearchLimits
    check_cancelled: Callable[[], None]

    async def execute(
        self,
        db: Any,
        snapshot: dict[str, Any],
        plan: DispatchPlan,
    ) -> dict[str, Any]:
        self.check_cancelled()
        tasks = plan.tasks
        autonomy_gateway = self.autonomy_gateway
        capacity = ProviderCapacity.for_gateway(autonomy_gateway, plan.external_provider_health)

        async def generate(gateway, _db, data, task):
            self.check_cancelled()
            return await generate_for_research_task(
                gateway,
                self.gateway_db,
                data,
                task,
                limits=self.limits,
                capacity=capacity,
            )

        generated_candidates: List[dict] = []
        all_experiments: List[dict] = []
        task_results: List[dict] = []
        external_status_counts: Dict[str, int] = {}
        total_attempt_count = 0
        total_network_request_count = 0
        total_real_request_count = 0
        total_compatibility_skip_count = 0
        total_cooldown_skip_count = 0
        total_compatibility_failure_count = 0
        total_effective_response_count = 0
        total_empty_200_response_count = 0
        total_request_status_counts: Dict[str, int] = {}
        total_selected_count = 0
        total_evidence_count = 0
        last_error_type = None
        last_error = None
        elapsed_seconds = 0.0
        persistence_failures: List[dict[str, Any]] = []
        shared_generation_context_preloaded = await _prepare_shared_generation_context(autonomy_gateway, db, snapshot)
        has_bulk_tasks = bool(
            [task for task in tasks if str(task.get("task_source") or "").strip().lower() == "bulk_stock_matrix"]
        )
        effective_research_concurrency, effective_bulk_research_concurrency = self.limits.lanes(
            capacity,
            has_bulk_tasks=has_bulk_tasks,
        )
        split_bulk_concurrency = bool(
            has_bulk_tasks and effective_bulk_research_concurrency != effective_research_concurrency
        )
        sem = asyncio.Semaphore(effective_research_concurrency)
        bulk_sem = asyncio.Semaphore(effective_bulk_research_concurrency) if split_bulk_concurrency else sem

        async def _run_one_task(task: dict) -> None:
            nonlocal total_attempt_count, total_network_request_count
            nonlocal total_real_request_count
            nonlocal total_compatibility_skip_count, total_cooldown_skip_count
            nonlocal total_compatibility_failure_count, total_effective_response_count, total_empty_200_response_count
            nonlocal total_selected_count, total_evidence_count
            nonlocal last_error_type, last_error, elapsed_seconds
            task_source = str(dict(task or {}).get("task_source") or "").strip().lower()
            task_sem = bulk_sem if task_source == "bulk_stock_matrix" else sem

            def _record_task_persistence_failure(operation: str, exc: Exception) -> None:
                logger.warning("StrategyFactory: %s failed: %s", operation, exc)
                record_persistence_failure(
                    persistence_failures,
                    operation,
                    exc,
                    stage="autonomy",
                )

            self.check_cancelled()
            execution = await execute_autonomy_task(
                AutonomyTaskExecutionContext(
                    task=dict(task or {}),
                    task_semaphore=task_sem,
                    db=db,
                    snapshot=snapshot,
                    autonomy_gateway=autonomy_gateway,
                    persist_task_evidence=diagnostics.persist_task_evidence,
                    extract_event_context=_extract_event_context,
                    call_optional_async=_call_optional_async,
                    record_persistence_failure=_record_task_persistence_failure,
                    generate_for_research_task=generate,
                    extract_cycle_llm_generation=diagnostics.extract_cycle_llm_generation,
                    extract_cycle_lifecycle=diagnostics.extract_cycle_lifecycle,
                    extract_cycle_generated_count=diagnostics.extract_cycle_generated_count,
                    extract_cycle_reviewed_count=diagnostics.extract_cycle_reviewed_count,
                    extract_cycle_candidates=diagnostics.extract_cycle_candidates,
                    extract_cycle_experiments=diagnostics.extract_cycle_experiments,
                    enrich_candidate_targeting=diagnostics.enrich_candidate_targeting,
                    build_research_task_run_result_summary=diagnostics.build_research_task_run_result_summary,
                    summarize_request_status_counts=diagnostics.summarize_external_request_status_counts,
                    count_network_requests=diagnostics.count_external_network_requests,
                    count_real_requests=diagnostics.count_external_real_requests,
                    request_is_compatibility_failure=diagnostics.request_is_compatibility_failure,
                    request_is_empty_200_response=diagnostics.request_is_empty_200_response,
                    normalize_external_request_status=diagnostics.normalize_external_request_status,
                    summarize_autonomy_lifecycle=self.lifecycle.summarize_autonomy_lifecycle,
                    autonomy_phase_order=self.lifecycle.AUTONOMY_PHASE_ORDER,
                )
            )
            generated_candidates.extend(execution.generated_candidates)
            all_experiments.extend(execution.experiments)
            external_status_counts[execution.external_status] = (
                external_status_counts.get(execution.external_status, 0) + 1
            )
            total_attempt_count += int(execution.request_metrics.get("attempt_count") or 0)
            total_network_request_count += int(execution.request_metrics.get("network_request_count") or 0)
            total_real_request_count += int(execution.request_metrics.get("real_request_count") or 0)
            total_compatibility_skip_count += int(execution.request_metrics.get("compatibility_skip_count") or 0)
            total_cooldown_skip_count += int(execution.request_metrics.get("cooldown_skip_count") or 0)
            total_compatibility_failure_count += int(execution.request_metrics.get("compatibility_failure_count") or 0)
            total_effective_response_count += int(execution.request_metrics.get("effective_response_count") or 0)
            total_empty_200_response_count += int(execution.request_metrics.get("empty_200_response_count") or 0)
            for request_status, count in dict(execution.request_metrics.get("request_status_counts") or {}).items():
                total_request_status_counts[request_status] = total_request_status_counts.get(request_status, 0) + int(
                    count or 0
                )
            total_selected_count += int(execution.selected_count or 0)
            total_evidence_count += int(execution.evidence_count or 0)
            if execution.last_error_type:
                last_error_type = execution.last_error_type
                last_error = execution.last_error
            elapsed_seconds += float(execution.elapsed_seconds or 0.0)
            task_results.append(execution.task_result_summary)

        # 有界并发执行所有研究任务
        if tasks:
            logger.info(
                "StrategyFactory: running %d research tasks with concurrency=%d",
                len(tasks),
                effective_research_concurrency,
            )
            # Under a parent timeout or a failed sibling, join every worker's
            # cleanup before releasing the repository.
            workers = [asyncio.create_task(_run_one_task(task)) for task in tasks]
            try:
                await asyncio.gather(*workers)
            except BaseException:
                for worker in workers:
                    if not worker.done():
                        worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                raise

        lifecycle_metrics = diagnostics.aggregate_task_lifecycle_metrics(task_results, self.lifecycle)
        selected_feedback_summary = summarize_task_feedback_controls(tasks)
        stage = build_autonomy_stage_summary(
            task_results=task_results,
            task_source_counts=plan.task_source_counts,
            event_task_count=plan.event_task_count,
            bulk_report=plan.bulk_report,
            bulk_cursor=plan.bulk_cursor,
            generated_candidates=generated_candidates,
            all_experiments=all_experiments,
            external_status_counts=external_status_counts,
            total_attempt_count=total_attempt_count,
            total_network_request_count=total_network_request_count,
            total_real_request_count=total_real_request_count,
            total_compatibility_skip_count=total_compatibility_skip_count,
            total_cooldown_skip_count=total_cooldown_skip_count,
            total_compatibility_failure_count=total_compatibility_failure_count,
            total_effective_response_count=total_effective_response_count,
            total_empty_200_response_count=total_empty_200_response_count,
            total_request_status_counts=total_request_status_counts,
            total_selected_count=total_selected_count,
            total_evidence_count=total_evidence_count,
            last_error_type=last_error_type,
            last_error=last_error,
            elapsed_seconds=elapsed_seconds,
            external_provider_health=plan.external_provider_health,
            effective_research_concurrency=effective_research_concurrency,
            has_bulk_tasks=has_bulk_tasks,
            effective_bulk_research_concurrency=effective_bulk_research_concurrency,
            bulk_tasks_use_external_llm=capacity.bulk_external,
            research_task_timeout_sec=self.limits.task_timeout,
            task_budget_meta=plan.task_budget_meta,
            selected_feedback_summary=selected_feedback_summary,
            external_provider_control=plan.external_provider_control,
            generator_mode_controls=plan.generator_mode_controls,
            shared_generation_context_preloaded=shared_generation_context_preloaded,
            persistence_failures=persistence_failures,
            lifecycle_metrics=lifecycle_metrics,
            combined_scan_report=plan.combined_scan_report,
        )
        stage = attach_autonomy_stage_artifacts(
            stage=stage,
            scan_task_artifact=plan.scan_task_artifact,
            bulk_task_artifact=plan.bulk_task_artifact,
            generated_candidates=generated_candidates,
            all_experiments=all_experiments,
            build_task_artifact=build_task_artifact,
            build_candidate_artifact=build_candidate_artifact,
            build_research_evidence_artifact=build_research_evidence_artifact,
        )
        if plan.full_market_topn:
            stage["full_market_topn"] = plan.full_market_topn
        return {
            "stage": stage,
            "candidates": generated_candidates,
            "experiments": all_experiments,
            "full_market_topn": plan.full_market_topn,
            "full_market_score_rows": plan.full_market_score_rows,
        }
