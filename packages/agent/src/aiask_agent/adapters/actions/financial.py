"""Validate manager arguments and keep orders and execution plans in preview mode."""

from __future__ import annotations

import time
from collections.abc import Callable
from importlib import import_module
from typing import Any

from ...financial_safety import (
    FINANCIAL_MANAGER_CONFIRMED_ACTIONS,
    FINANCIAL_MANAGER_DRY_RUN_REQUIRED_ERROR,
    normalize_financial_confirmed_action_params,
)
from ...numeric import bounded_int
from ..registered_tools import bind_tool, resolve_result
from .common import _dependency_missing, _execution_failed


def _invalid_financial_params(action: str, detail: str) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "configured": False,
            "action": action,
            "detail": detail,
        },
        "error": detail,
        "error_code": "FINANCIAL_MANAGER_INVALID_PARAMS",
    }


def _financial_scope_blocked(action: str, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "target_tool": "financial_manager",
            "target_action": action,
            "params": dict(params or {}),
            "detail": "Financial Manager confirmed execution is restricted to the allowlisted Desktop scope.",
        },
        "error": "financial manager confirmed execution is outside the allowlisted scope",
        "error_code": "FINANCIAL_MANAGER_EXECUTOR_SCOPE_BLOCKED",
    }


def _financial_dry_run_required(action: str, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "target_tool": "financial_manager",
            "target_action": action,
            "params": dict(params or {}),
            "detail": "This Financial Manager confirmed action is limited to dry-run execution.",
        },
        "error": "financial manager confirmed action requires dry_run=true",
        "error_code": "FINANCIAL_MANAGER_DRY_RUN_REQUIRED",
    }


def _load_manager_callable(
    *,
    module_name: str,
    register_name: str,
    tool_name: str,
) -> Callable[..., Any]:
    register = getattr(import_module(module_name), register_name)
    return bind_tool(register, tool_name, missing=f"{tool_name} was not registered from {module_name}")


def _normalize_financial_payload(action: str, params: dict[str, Any]) -> dict[str, Any]:
    payload = normalize_financial_confirmed_action_params(action, params)
    if action in {"watchlist_manager.add", "watchlist_manager.remove"}:
        group = payload.get("group") or payload.get("group_id")
        if group:
            payload["group_id"] = str(group)
        if not str(payload.get("code") or "").strip():
            raise KeyError("code")
    elif action == "portfolio_manager.create":
        if not str(payload.get("name") or "").strip():
            raise KeyError("name")
    elif action == "portfolio_manager.add_holding":
        if payload.get("shares") is None:
            candidate = payload.get("quantity")
            if candidate is not None:
                payload["shares"] = candidate
        if payload.get("cost_price") is None and payload.get("price") is not None:
            payload["cost_price"] = payload.get("price")
        for required in ("portfolio_id", "code", "shares"):
            if payload.get(required) in {None, ""}:
                raise KeyError(required)
    elif action == "execution_manager.create_plan":
        algorithm = str(payload.get("algorithm") or "twap").strip().lower()
        if algorithm not in {"twap", "vwap"}:
            raise ValueError("algorithm")
        quantity = payload.get("total_quantity", payload.get("quantity", payload.get("total_shares")))
        duration = payload.get("duration_minutes", payload.get("duration", 60))
        if quantity in {None, ""}:
            raise KeyError("quantity")
        if not str(payload.get("code") or "").strip():
            raise KeyError("code")
        payload["algorithm"] = algorithm
        payload["total_quantity"] = quantity
        payload["total_shares"] = quantity
        payload["duration_minutes"] = duration
        payload["duration"] = duration
        payload["dry_run"] = True
    elif action == "paper_trading_manager.submit_order":
        quantity = payload.get("quantity", payload.get("shares"))
        if quantity in {None, ""}:
            raise KeyError("quantity")
        if not str(payload.get("code") or "").strip():
            raise KeyError("code")
        payload["quantity"] = quantity
        payload["shares"] = quantity
        payload["dry_run"] = True
    return payload


async def _execute_financial_manager(action: str, params: dict[str, Any]) -> dict[str, Any]:
    allowlisted = set(FINANCIAL_MANAGER_CONFIRMED_ACTIONS)
    if action not in allowlisted:
        return _financial_scope_blocked(action, params)

    try:
        payload = _normalize_financial_payload(action, params)
    except KeyError as exc:
        return _invalid_financial_params(action, f"missing required parameter: {exc.args[0]}")
    except ValueError as exc:
        if str(exc) == FINANCIAL_MANAGER_DRY_RUN_REQUIRED_ERROR:
            return _financial_dry_run_required(action, params)
        if str(exc) == "algorithm":
            return _invalid_financial_params(action, "algorithm must be twap or vwap")
        return _invalid_financial_params(action, str(exc))

    if action == "paper_trading_manager.submit_order":
        preview = {
            "preview_id": f"paper_preview_{int(time.time() * 1000)}",
            "status": "dry_run_preview",
            "dry_run": True,
            "manager": "paper_trading_manager",
            "action": "place_order",
            "code": str(payload.get("code") or ""),
            "side": str(payload.get("side") or payload.get("direction") or "buy"),
            "quantity": bounded_int(payload.get("quantity") or payload.get("shares"), default=0, minimum=0),
            "order_type": str(payload.get("order_type") or "market"),
            "account_id": payload.get("account_id"),
            "user_id": payload.get("user_id"),
            "note": "Financial Manager Desktop keeps paper order confirmed execution in dry-run preview mode only.",
        }
        return {"success": True, "data": preview, "error": None}

    try:
        if action.startswith("watchlist_manager."):
            fn = _load_manager_callable(
                module_name="akshare_mcp.tools.managers.watchlist_manager",
                register_name="register_watchlist_manager",
                tool_name="watchlist_manager",
            )
            manager_action = "add" if action.endswith(".add") else "remove"
            return await resolve_result(fn(action=manager_action, params=payload))
        if action.startswith("portfolio_manager."):
            fn = _load_manager_callable(
                module_name="akshare_mcp.tools.managers.portfolio_manager",
                register_name="register_portfolio_manager",
                tool_name="portfolio_manager",
            )
            manager_action = action.split(".", 1)[1]
            return await resolve_result(fn(action=manager_action, params=payload))
        if action == "execution_manager.create_plan":
            fn = _load_manager_callable(
                module_name="akshare_mcp.tools.managers.execution_manager",
                register_name="register_execution_manager",
                tool_name="execution_manager",
            )
            return await resolve_result(
                fn(
                    action=str(payload.get("algorithm") or "twap"),
                    params=payload,
                    dry_run=True,
                )
            )
    except ModuleNotFoundError as exc:
        return _dependency_missing(exc, dependency="financial_manager")
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="financial_manager")

    return _financial_scope_blocked(action, params)
