"""Run the deep stock analysis and report its individual stages."""
from __future__ import annotations

import time
from typing import Any

from ...services.lineage_tracker import LineageContext
from ...services.stock_deep_analysis import run_stock_deep_analysis
from ...utils import normalize_code, resolve_existing_security_code_async
from ..manager_protocol import fail_with_meta, ok_with_meta
from ..pit_middleware import build_pit_meta_simple
from ._shared import _meta_quality


async def analyze_stock_product_workflow(
    code: str = "",
    task: str = "deep_analysis",
    investment_style: str = "balanced",
    user_id: str | None = None,
    market: str = "cn",
    run_id: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    source_chain = ["workflow.stock_deep_analysis", "service.stock_deep_analysis"]
    validated_code, _, validation_error = await resolve_existing_security_code_async(code=code)
    lineage = LineageContext.create(
        "analyze_stock_product_workflow",
        security_code=normalize_code(code),
        run_id=run_id,
    )
    try:
        if validation_error:
            return fail_with_meta(
                validation_error,
                tool_name="analyze_stock_product_workflow",
                action=str(task or "deep_analysis"),
                started_at=started_at,
                source_chain=source_chain,
                error_code="INVALID_PARAMS",
                extra_meta={
                    "side_effect": {"level": "stateful", "target": normalize_code(code), "confirmation_required": False},
                    "pit": build_pit_meta_simple(as_of),
                    "lineage": lineage.to_meta(),
                    "quality": {"status": "invalid_params", "workflow": "analyze_stock_product_workflow"},
                    "degraded": True,
                },
            )
        payload = await run_stock_deep_analysis(
            code=str(validated_code),
            task=task,
            user_id=user_id,
            investment_style=investment_style,
            market=market,
            run_id=run_id,
        )
        stage_steps = [
            {
                "step": str(item.get("stage") or ""),
                "success": bool(item.get("success")),
                "output": dict(item),
            }
            for item in list(payload.get("steps") or [])
            if isinstance(item, dict)
        ]
        return ok_with_meta(
            payload,
            tool_name="analyze_stock_product_workflow",
            action=str(task or "deep_analysis"),
            started_at=started_at,
            source_chain=source_chain,
            extra_meta={
                "quality": _meta_quality(
                    workflow_name="analyze_stock_product_workflow",
                    steps=stage_steps,
                    extra={
                        "run_id": payload.get("run_id"),
                        "report_ready": bool((payload.get("summary") or {}).get("report_ready")),
                    },
                ),
                "side_effect": {
                    "level": "stateful",
                    "target": str(validated_code),
                    "confirmation_required": False,
                    "idempotent": False,
                },
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage.to_meta(),
                "degraded": payload.get("status") != "completed",
            },
        )
    except Exception as exc:
        return fail_with_meta(
            str(exc),
            tool_name="analyze_stock_product_workflow",
            action=str(task or "deep_analysis"),
            started_at=started_at,
            source_chain=source_chain,
            error_code="INTERNAL_ERROR",
            extra_meta={
                "side_effect": {"level": "stateful", "target": normalize_code(code), "confirmation_required": False},
                "pit": build_pit_meta_simple(as_of),
                "lineage": lineage.to_meta(),
                "quality": {"status": "failed", "workflow": "analyze_stock_product_workflow"},
                "degraded": True,
            },
        )
