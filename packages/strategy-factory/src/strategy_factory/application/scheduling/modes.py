"""Run the primary, optional paper follow-up and read-only comparison in order."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Optional
from ..factory_execution import (
    FactoryExecutionMode,
    resolve_factory_execution_mode,
    build_artifact_refs,
    build_run_artifacts,
    build_shadow_parity_result,
)
from .._runtime_toggles import strategy_factory_gate3_record_only_enabled as _gate3_record_only_enabled
from ..services.task_orchestrator import AutonomyReplay

logger = logging.getLogger(__name__)


async def run_in_mode(
    resolved_db,
    *,
    execute_cycle: Callable[..., Awaitable[tuple[dict[str, Any], list[dict[str, Any]]]]],
    paper_timeout_sec: float,
    previous_result: Optional[dict[str, Any]],
    execution_mode: FactoryExecutionMode | str,
    target_codes: Optional[list[str]] = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    resolved_mode = resolve_factory_execution_mode(execution_mode)
    paired = resolved_mode == FactoryExecutionMode.SHADOW_READONLY
    standalone_shadow = resolved_mode == FactoryExecutionMode.STOCK_FIRST_OBSERVE_SHADOW
    replay = AutonomyReplay() if paired else None
    primary_result, persistence_failures = await execute_cycle(
        resolved_db,
        previous_result=previous_result,
        execution_mode=resolved_mode,
        parity_role="shadow" if standalone_shadow else "primary",
        read_only=standalone_shadow,
        replay=replay,
        target_codes=target_codes,
    )

    def _set_paper_trading_cycle(payload: dict[str, Any]) -> None:
        primary_result["paper_trading_cycle"] = payload
        if isinstance(primary_result.get("summary"), dict):
            primary_result["summary"]["paper_trading_cycle"] = payload

    if (primary_result.get("summary") or {}).get("error") == "runtime_boundary_failed":
        _set_paper_trading_cycle(
            {
                "status": "skipped",
                "skipped": True,
                "reason": "runtime_boundary_failed",
                "write_path": "paper_trading_cycle",
            }
        )
        return primary_result, persistence_failures
    if paired or standalone_shadow:
        _set_paper_trading_cycle(
            {
                "status": "skipped",
                "skipped": True,
                "reason": "shadow_readonly",
                "write_path": "paper_trading_cycle",
            }
        )
    elif _gate3_record_only_enabled():
        _set_paper_trading_cycle(
            {
                "status": "skipped",
                "skipped": True,
                "reason": "gate3_record_only",
                "write_path": "paper_trading_cycle",
            }
        )
    else:
        # PR-D1: 策略工厂 cycle 完成后，执行模拟盘日循环
        try:
            from strategy_factory.application.research.paper_trading_scheduler import run_paper_trading_cycle

            logger.info(
                "StrategyFactory: starting paper trading post-cycle timeout=%gs",
                paper_timeout_sec,
            )
            paper_result = await asyncio.wait_for(
                run_paper_trading_cycle(resolved_db),
                timeout=paper_timeout_sec,
            )
            _set_paper_trading_cycle(paper_result)
        except asyncio.TimeoutError:
            logger.warning(
                "StrategyFactory: paper trading post-cycle timed out after %gs",
                paper_timeout_sec,
            )
            _set_paper_trading_cycle(
                {
                    "status": "timeout",
                    "error": f"paper trading cycle exceeded {paper_timeout_sec:g}s",
                }
            )
        except Exception as _paper_exc:
            _set_paper_trading_cycle({"status": "failed", "error": str(_paper_exc)})
    if resolved_mode != FactoryExecutionMode.SHADOW_READONLY:
        return primary_result, persistence_failures

    shadow_run_id = f"{str(primary_result.get('run_id') or '').strip()}__shadow"
    shadow_trace_id = str(primary_result.get("trace_id") or "").strip()
    shadow_result: Optional[dict[str, Any]] = None
    try:
        shadow_result, shadow_failures = await execute_cycle(
            resolved_db,
            previous_result=previous_result,
            execution_mode=resolved_mode,
            parity_role="shadow",
            read_only=True,
            replay=replay,
            run_id=shadow_run_id,
            trace_id=shadow_trace_id,
            target_codes=target_codes,
        )
        persistence_failures.extend(shadow_failures)
        parity_result = build_shadow_parity_result(primary_result, shadow_result)
        primary_result["shadow_run"] = {
            "run_id": shadow_result.get("run_id"),
            "trace_id": shadow_result.get("trace_id"),
            "status": shadow_result.get("status"),
            "summary": dict(shadow_result.get("summary") or {}),
            "read_only": True,
        }
    except Exception as exc:
        logger.warning("StrategyFactory: shadow readonly execution failed: %s", exc, exc_info=True)
        parity_result = {
            "comparison_contract_version": "strategy_factory.shadow_parity.v1",
            "status": "shadow_failed",
            "mismatch_count": 1,
            "mismatches": ["shadow_run_error"],
            "comparisons": {},
            "error_type": exc.__class__.__name__,
            "error": str(exc),
        }
    primary_result["parity_result"] = parity_result
    summary = dict(primary_result.get("summary") or {})
    summary["parity_status"] = parity_result.get("status")
    summary["shadow_readonly_enabled"] = True
    summary["shadow_run_id"] = shadow_run_id
    primary_result["summary"] = summary
    primary_result["artifacts"] = build_run_artifacts(primary_result)
    primary_result["artifact_refs"] = build_artifact_refs(primary_result.get("artifacts") or [])
    return primary_result, persistence_failures
