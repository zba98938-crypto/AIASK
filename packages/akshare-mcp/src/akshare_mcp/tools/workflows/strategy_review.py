"""Review strategy lifecycle, promotion and optional runtime actions."""
from __future__ import annotations

import time
from typing import Any

from ...services.lineage_tracker import LineageContext
from ..manager_protocol import fail_with_meta, ok_with_meta
from ..managers.strategy_manager import strategy_manager
from ..pit_middleware import build_pit_meta_simple
from ..skills_strategy_workflows import build_strategy_review_workflow_payload
from ._shared import _collect_failed_steps, _meta_quality


async def strategy_review_workflow(
    strategy_id: str,
    include_factory_status: bool = True,
    include_review_report: bool = True,
    include_runtime_alerts: bool = True,
    run_factory_once: bool = False,
    run_runtime_cycle: bool = False,
    idempotency_key: str | None = None,
    as_of: str | None = None,
    actor_id: str | None = None,
    actor_roles: list[str] | None = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    resolved_strategy_id = str(strategy_id or "").strip()
    steps: list[dict[str, Any]] = []
    source_chain = ["workflow.strategy_review", "resource.strategy_review", "manager.strategy_manager"]
    lineage_ctx = LineageContext.create("strategy_review_workflow", strategy_id=resolved_strategy_id)
    try:
        result_payload = await build_strategy_review_workflow_payload(
            resolved_strategy_id,
            runtime_strategy_manager=strategy_manager,
            include_factory_status=include_factory_status,
            include_review_report=include_review_report,
            include_runtime_alerts=include_runtime_alerts,
            run_factory_once=run_factory_once,
            run_runtime_cycle=run_runtime_cycle,
            runtime_alert_limit=20,
            as_of=as_of,
            actor_id=actor_id,
            actor_roles=actor_roles,
        )
        steps = list(result_payload.get("steps") or [])
        failed_steps = _collect_failed_steps(steps)

        return ok_with_meta(
            result_payload,
            tool_name="strategy_review_workflow",
            action="review",
            started_at=started_at,
            source_chain=source_chain,
            extra_meta={
                "quality": _meta_quality(workflow_name="strategy_review_workflow", steps=steps),
                "side_effect": {
                    "level": "stateful" if (run_factory_once or run_runtime_cycle) else "read_only",
                    "target": resolved_strategy_id,
                    "confirmation_required": False,
                    "idempotent": False if (run_factory_once or run_runtime_cycle) else True,
                },
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage_ctx.to_meta(),
                "idempotency_key": idempotency_key,
                "degraded": bool(failed_steps),
            },
        )
    except Exception as exc:
        completed_stages = [s["step"] for s in steps if s.get("success")]
        return fail_with_meta(
            str(exc),
            tool_name="strategy_review_workflow",
            action="review",
            started_at=started_at,
            source_chain=source_chain,
            error_code="INTERNAL_ERROR",
            extra_meta={
                "quality": {"status": "failed", "workflow": "strategy_review_workflow"},
                "side_effect": {"level": "stateful" if (run_factory_once or run_runtime_cycle) else "read_only", "target": resolved_strategy_id},
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage_ctx.to_meta(),
                "idempotency_key": idempotency_key,
                "degraded": True,
                "workflow_stage": {
                    "completed_stages": completed_stages,
                    "last_completed_stage": completed_stages[-1] if completed_stages else None,
                    "recoverable": True,
                    "failed_at": "strategy_review_workflow",
                },
            },
        )
