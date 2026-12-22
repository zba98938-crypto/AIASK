"""Plan a bounded autonomy batch without owning execution, clocks or persisted counters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any, Callable

from ..factory_execution import resolve_runtime_mode_flags
from .._budget_feedback import (
    extract_feedback_root,
    normalize_text as _normalize_feedback_text,
    summarize_task_feedback_controls,
)
from .._bulk_planner_summary import (
    build_bulk_planner_error_report,
    build_default_bulk_report,
    normalize_bulk_report_summary,
)
from .._combined_scan_report import build_combined_scan_report
from .._autonomy_task_selection import (
    apply_scheduler_planning_controls,
    build_scan_only_task_budget_meta,
    merge_autonomy_tasks_with_budget,
)
from .diagnostics import build_task_scan_artifact
from .backpressure import (
    load_recent_factory_run_summaries,
    build_external_provider_control,
    build_generator_mode_controls,
)
from .policy import ResearchLimits, SchedulingPolicy

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class DispatchPlan:
    tasks: list[dict[str, Any]]
    task_source_counts: dict[str, int]
    event_task_count: int
    scan_task_artifact: dict[str, Any]
    bulk_task_artifact: dict[str, Any]
    bulk_report: dict[str, Any]
    bulk_cursor: dict[str, Any]
    task_budget_meta: dict[str, Any]
    external_provider_health: dict[str, Any]
    external_provider_control: dict[str, Any]
    generator_mode_controls: dict[str, Any]
    combined_scan_report: dict[str, Any]
    full_market_topn: dict[str, Any]
    full_market_score_rows: list[dict[str, Any]]


def _control_summary(tasks, external_provider_control, generator_mode_controls) -> dict[str, Any]:
    feedback = summarize_task_feedback_controls(tasks)
    return {
        "feedback_control_mode_counts": dict(feedback.get("feedback_control_mode_counts") or {}),
        "feedback_legacy_control_mode_counts": dict(
            feedback.get("feedback_legacy_control_mode_counts") or feedback.get("feedback_control_mode_counts") or {}
        ),
        "feedback_skill_control_mode_counts": dict(feedback.get("feedback_skill_control_mode_counts") or {}),
        "feedback_target_pool_control_mode_counts": dict(
            feedback.get("feedback_target_pool_control_mode_counts") or {}
        ),
        "feedback_holding_bucket_control_mode_counts": dict(
            feedback.get("feedback_holding_bucket_control_mode_counts") or {}
        ),
        "feedback_generator_mode_control_mode_counts": dict(
            feedback.get("feedback_generator_mode_control_mode_counts") or {}
        ),
        "feedback_skill_target_pool_control_mode_counts": dict(
            feedback.get("feedback_skill_target_pool_control_mode_counts") or {}
        ),
        "feedback_skill_holding_bucket_control_mode_counts": dict(
            feedback.get("feedback_skill_holding_bucket_control_mode_counts") or {}
        ),
        "feedback_skill_generator_mode_control_mode_counts": dict(
            feedback.get("feedback_skill_generator_mode_control_mode_counts") or {}
        ),
        "feedback_cooldown_task_count": int(feedback.get("feedback_cooldown_task_count") or 0),
        "feedback_blocked_task_count": int(feedback.get("feedback_blocked_task_count") or 0),
        "suppressed_families": list(feedback.get("suppressed_families") or []),
        "suppressed_target_pools": list(feedback.get("suppressed_target_pools") or []),
        "suppressed_generator_modes": list(feedback.get("suppressed_generator_modes") or []),
        "external_llm_provider_control_mode": external_provider_control.get("control_mode"),
        "external_llm_provider_control_reasons": list(external_provider_control.get("control_reasons") or []),
        "generator_mode_controls": dict(generator_mode_controls or {}),
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class DispatchPlanner:
    """Select the ordered set of scan and matrix tasks before any generation starts."""

    scanner_factory: Callable[[], Any]
    matrix: Any
    limits: ResearchLimits
    policy: SchedulingPolicy
    now: Callable[[], datetime]
    cursor: dict[str, Any]
    cycle_index: int
    execution_mode: str
    previous_result: dict[str, Any] | None = None

    async def plan(self, db: Any, snapshot: dict[str, Any], health: dict[str, Any]) -> DispatchPlan:
        scanner = self.scanner_factory()
        scan_report = await scanner.scan(db, snapshot)
        factor_research = dict(snapshot.get("factor_research") or {})
        feedback_root = extract_feedback_root(
            factor_research.get("lifecycle_feedback_input") or factor_research.get("budget_feedback") or {}
        )
        recent_run_summaries = await load_recent_factory_run_summaries(
            db, previous_result=self.previous_result, limit=4
        )
        external_provider_health = dict(health)
        external_provider_control = build_external_provider_control(
            recent_run_summaries,
            external_provider_health,
        )
        generator_mode_controls = build_generator_mode_controls(
            recent_run_summaries,
            feedback_root=feedback_root,
        )
        scan_tasks = apply_scheduler_planning_controls(
            list(scan_report.get("tasks") or []),
            feedback_root=feedback_root,
            provider_control=external_provider_control,
            generator_mode_controls=generator_mode_controls,
        )
        scan_summary = dict(scan_report.get("summary") or {})
        scan_summary.update(_control_summary(scan_tasks, external_provider_control, generator_mode_controls))
        scan_report = {**scan_report, "summary": scan_summary, "tasks": scan_tasks}
        scan_task_artifact = dict(scan_report.get("task_artifact") or {})
        if not scan_task_artifact:
            scan_task_artifact = build_task_scan_artifact(
                scan_report,
                task_source_counts=dict(scan_summary.get("task_sources") or {}),
                event_task_count=int(scan_summary.get("event_task_count") or 0),
                snapshot_task_count=int((scan_summary.get("task_sources") or {}).get("snapshot") or 0),
                bulk_stock_task_count=0,
            )
        scan_summary.update(
            {
                "task_artifact_contract_version": scan_task_artifact.get("contract_version"),
                "task_artifact_available": bool(scan_task_artifact.get("available")),
            }
        )
        scan_report = {
            **scan_report,
            "summary": scan_summary,
            "task_artifact": scan_task_artifact,
        }
        bulk_cursor = dict(self.cursor)
        bulk_window_state = self.policy.bulk_window(self.now())
        runtime_mode_flags = resolve_runtime_mode_flags(
            snapshot.get("factory_execution_mode") or snapshot.get("execution_mode") or self.execution_mode
        )
        if bool(runtime_mode_flags.get("stock_first_observe_mode")) and not bool(
            bulk_window_state.get("run_window_active")
        ):
            bulk_window_state = {
                **bulk_window_state,
                "configured_enabled": True,
                "run_window_active": True,
                "skip_reason": None,
                "activation_source": "stock_first_observe_mode",
            }
        resume_from_cursor = bool(
            bulk_cursor.get("available")
            and bulk_cursor.get("enabled")
            and str(bulk_cursor.get("source") or "").strip().lower() in {"last_result", "persisted_run"}
            and not bool(bulk_window_state.get("run_window_active"))
        )
        if resume_from_cursor:
            bulk_window_state = {
                **bulk_window_state,
                "configured_enabled": True,
                "run_window_active": True,
                "skip_reason": None,
            }
        bulk_report: dict[str, Any] = build_default_bulk_report(
            bulk_window_state,
            bulk_cursor,
        )
        if bool(bulk_window_state.get("run_window_active")):
            try:
                bulk_report = await self.matrix.plan(
                    db,
                    {
                        **snapshot,
                        "bulk_stock_matrix_task_offset": int(bulk_cursor.get("next_task_offset") or 0),
                        "bulk_stock_matrix_universe_offset": int(bulk_cursor.get("next_universe_offset") or 0),
                        "bulk_stock_matrix_cycle_index": int(self.cycle_index),
                        "bulk_stock_matrix_cursor_source": bulk_cursor.get("source"),
                        "bulk_stock_matrix_cursor_resume_from_run_id": bulk_cursor.get("resume_from_run_id"),
                    },
                )
            except Exception as exc:
                logger.warning("StrategyFactory: bulk stock-strategy matrix planning failed: %s", exc)
                bulk_report = build_bulk_planner_error_report(
                    bulk_window_state,
                    bulk_cursor,
                    exc,
                )
        bulk_report = normalize_bulk_report_summary(
            bulk_report,
            bulk_window_state,
            bulk_cursor,
        )
        full_market_score_rows = [
            dict(item or {})
            for item in list(bulk_report.pop("full_market_score_rows", []) or [])
            if isinstance(item, dict)
        ]
        full_market_topn = dict(bulk_report.get("full_market_topn") or {})
        run_id_hint = str(snapshot.get("factory_run_id") or snapshot.get("run_id") or "").strip()
        trace_id_hint = str(snapshot.get("trace_id") or "").strip()
        if full_market_topn and run_id_hint:
            full_market_topn["snapshot_id"] = (
                str(full_market_topn.get("snapshot_id") or "").strip() or f"fmt_{run_id_hint}"
            )
            full_market_topn["portfolio_candidate_id"] = (
                str(full_market_topn.get("portfolio_candidate_id") or "").strip() or f"factory_topn_{run_id_hint}"
            )
            full_market_topn["run_id"] = run_id_hint
            full_market_topn["trace_id"] = trace_id_hint or None
            full_market_topn["correlation_id"] = run_id_hint
        bulk_summary = dict(bulk_report.get("summary") or {})
        bulk_tasks = apply_scheduler_planning_controls(
            list(bulk_report.get("tasks") or []),
            feedback_root=feedback_root,
            provider_control=external_provider_control,
            generator_mode_controls=generator_mode_controls,
        )
        bulk_summary.update(_control_summary(bulk_tasks, external_provider_control, generator_mode_controls))
        bulk_report = {**bulk_report, "summary": bulk_summary, "tasks": bulk_tasks}
        bulk_task_artifact = dict(bulk_report.get("task_artifact") or {})
        if not bulk_task_artifact and bool((bulk_report.get("summary") or {}).get("enabled")):
            bulk_task_artifact = build_task_scan_artifact(
                bulk_report,
                task_source_counts={"bulk_stock_matrix": len(bulk_tasks)},
                event_task_count=0,
                snapshot_task_count=0,
                bulk_stock_task_count=len(bulk_tasks),
            )
        if bulk_task_artifact:
            bulk_summary.update(
                {
                    "task_artifact_contract_version": bulk_task_artifact.get("contract_version"),
                    "task_artifact_available": bool(bulk_task_artifact.get("available")),
                }
            )
            bulk_report = {
                **bulk_report,
                "summary": bulk_summary,
                "task_artifact": bulk_task_artifact,
            }
        if bulk_tasks:
            tasks, task_budget_meta = merge_autonomy_tasks_with_budget(
                scanner,
                scan_tasks,
                bulk_tasks,
                scan_limit=self.limits.scan_tasks,
                bulk_limit=self.limits.bulk_tasks,
                reserved_bulk=self.limits.reserved_bulk_tasks,
            )
        else:
            tasks = [
                dict(task or {})
                for task in list(scan_tasks or [])
                if not bool(dict(task or {}).get("feedback_generation_blocked"))
                and _normalize_feedback_text(dict(task or {}).get("feedback_control_mode"))
                not in {"suppress", "freeze"}
            ]
            tasks = tasks[: max(0, self.limits.scan_tasks)]
            task_budget_meta = build_scan_only_task_budget_meta(
                scan_tasks,
                tasks,
                scan_limit=self.limits.scan_tasks,
                reserved_bulk=self.limits.reserved_bulk_tasks,
            )
        task_source_counts = dict(scanner._build_task_source_counts(tasks))
        event_task_count = int(task_source_counts.get("event_driven", 0))
        combined_scan_report = build_combined_scan_report(
            scan_summary=scan_summary,
            tasks=tasks,
            task_source_counts=task_source_counts,
            event_task_count=event_task_count,
            bulk_tasks=bulk_tasks,
            bulk_report=bulk_report,
            bulk_cursor=bulk_cursor,
            task_budget_meta=task_budget_meta,
            external_provider_control=external_provider_control,
            generator_mode_controls=generator_mode_controls,
            opportunity_scan=scan_report,
        )
        return DispatchPlan(
            tasks=tasks,
            task_source_counts=task_source_counts,
            event_task_count=event_task_count,
            scan_task_artifact=scan_task_artifact,
            bulk_task_artifact=bulk_task_artifact,
            bulk_report=bulk_report,
            bulk_cursor=bulk_cursor,
            task_budget_meta=task_budget_meta,
            external_provider_health=external_provider_health,
            external_provider_control=external_provider_control,
            generator_mode_controls=generator_mode_controls,
            combined_scan_report=combined_scan_report,
            full_market_topn=full_market_topn,
            full_market_score_rows=full_market_score_rows,
        )
