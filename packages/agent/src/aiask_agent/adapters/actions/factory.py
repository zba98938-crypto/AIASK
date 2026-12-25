"""Factory status, scheduled data sync, factor mining and incubation."""

from __future__ import annotations

import asyncio
from typing import Any

from ...numeric import bounded_float, bounded_int
from ..registered_tools import bind_tool, resolve_result
from .common import _dependency_missing, _execution_failed, _public_desktop_result


async def factor_factory_status(limit: int = 50) -> dict[str, Any]:
    try:
        from akshare_mcp.services.factor_mining_factory.api import get_factor_pool_gateway
    except ModuleNotFoundError as exc:
        return _public_desktop_result(
            {
                "object": "aiask.factor_factory_status",
                "status": "unconfigured",
                "configured": False,
                "active_factors": [],
                "engine_health": {},
                "pool_health": {},
                "error": str(exc),
                "error_code": "MISSING_FACTOR_FACTORY",
                "secrets_redacted": True,
            }
        )

    try:
        gateway = get_factor_pool_gateway()
        pool_status = await asyncio.wait_for(gateway.get_pool_status(), timeout=15)
        active_factors = await asyncio.wait_for(
            gateway.get_active_factors(limit=bounded_int(limit, default=50, minimum=1, maximum=200)),
            timeout=15,
        )
        return _public_desktop_result(
            {
                "object": "aiask.factor_factory_status",
                "status": "ready",
                "configured": True,
                "factory": pool_status,
                "active_factors": list(active_factors or []),
                "engine_health": dict((pool_status or {}).get("engines") or {}),
                "pool_health": dict((pool_status or {}).get("pool_health") or {}),
                "secrets_redacted": True,
            }
        )
    except Exception as exc:
        return _public_desktop_result(
            {
                "object": "aiask.factor_factory_status",
                "status": "degraded",
                "configured": False,
                "active_factors": [],
                "engine_health": {},
                "pool_health": {},
                "error": str(exc),
                "error_code": "FACTOR_FACTORY_STATUS_FAILED",
                "secrets_redacted": True,
            }
        )


async def _execute_data_sync(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        from akshare_mcp.tools.managers.data_sync_manager import register_data_sync_manager
    except ModuleNotFoundError as exc:
        return _dependency_missing(exc, dependency="data_sync")

    try:
        fn = bind_tool(register_data_sync_manager, "data_sync_manager")
        normalized = "run_due_schedules" if action == "maintenance" else action
        if normalized not in {"sync", "run_due_schedules", "schedule", "cancel_task", "cancel_schedule"}:
            raise ValueError(f"unsupported data sync action: {action}")
        result = await asyncio.wait_for(
            resolve_result(
                fn(
                    action=normalized,
                    params=dict(params or {}),
                    codes=params.get("codes"),
                    task_type=params.get("task_type") or params.get("type"),
                    period=params.get("period"),
                    force=params.get("force"),
                    limit=params.get("limit"),
                    priority=params.get("priority"),
                )
            ),
            timeout=bounded_float(params.get("_timeout_seconds"), default=120.0, minimum=1.0, maximum=3600.0),
        )
        return result if isinstance(result, dict) else {"success": True, "data": result, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="data_sync")


async def _execute_factor_factory(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        from strategy_factory.runtime.default_bootstrap import ensure_default_runtime_services
        from strategy_factory.runtime.factor_mining import get_factor_mining_runtime
    except ModuleNotFoundError as exc:
        return _dependency_missing(exc, dependency="factor_factory")

    try:
        ensure_default_runtime_services()
        runtime = get_factor_mining_runtime()
        timeout = bounded_float(params.get("_timeout_seconds"), default=300.0, minimum=1.0, maximum=3600.0)
        if action == "run_once":
            result = await asyncio.wait_for(
                runtime.run_once(
                    trigger=str(params.get("trigger") or "desktop_intent"),
                    engines=[str(item) for item in list(params.get("engines") or [])] or None,
                    candidate_count=bounded_int(params.get("candidate_count") or params.get("candidates"), default=10, minimum=1, maximum=1000),
                    evolution_generations=bounded_int(params.get("evolution_generations") or params.get("generations"), default=2, minimum=0, maximum=100),
                    codes=[str(item) for item in list(params.get("codes") or [])] or None,
                ),
                timeout=timeout,
            )
        elif action == "maintenance":
            result = await asyncio.wait_for(runtime.run_maintenance(), timeout=timeout)
        else:
            raise ValueError(f"unsupported factor factory action: {action}")
        return {"success": bool(not isinstance(result, dict) or result.get("success") is not False), "data": result, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="factor_factory")


async def _execute_incubation_factory(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        from strategy_factory.runtime.default_bootstrap import ensure_default_runtime_services
        from strategy_factory.runtime.incubation import build_incubation_runtime
    except ModuleNotFoundError as exc:
        return _dependency_missing(exc, dependency="incubation_factory")

    try:
        ensure_default_runtime_services()
        timeout = bounded_float(params.get("_timeout_seconds"), default=600.0, minimum=1.0, maximum=3600.0)
        if action == "dry_run":
            runtime = build_incubation_runtime(dry_run=True)
            result = await asyncio.wait_for(runtime.run_once(), timeout=timeout)
        elif action == "run_once":
            runtime = build_incubation_runtime()
            result = await asyncio.wait_for(runtime.run_once(), timeout=timeout)
        elif action == "maintenance":
            runtime = build_incubation_runtime()
            result = {
                "status": "ready",
                "detail": "Incubation factory has no separate maintenance pass; status was refreshed.",
                "runner": runtime.status(),
            }
        else:
            raise ValueError(f"unsupported incubation factory action: {action}")
        return {"success": bool(not isinstance(result, dict) or result.get("success") is not False), "data": result, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="incubation_factory")
