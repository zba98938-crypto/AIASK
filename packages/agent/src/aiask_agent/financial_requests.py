"""Resolve the financial action and enforce its mode before looking up a runtime tool."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .financial_safety import (
    FINANCIAL_MANAGER_DRY_RUN_REQUIRED_ERROR,
    _financial_action_key,
    _financial_action_map,
    normalize_financial_confirmed_action_params,
)
from .request_context import tool_payload_with_request_context


@dataclass(frozen=True, slots=True)
class FinancialRequest:
    action: dict[str, Any]
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RejectedRequest:
    code: str
    error: str
    data: dict[str, Any] | None = None


def _prepare_action(payload: dict[str, Any], *, mode: str) -> FinancialRequest | RejectedRequest:
    key = _financial_action_key(str(payload.get("capability_id") or ""), str(payload.get("action_id") or ""))
    action = _financial_action_map().get(key)
    if not action:
        return RejectedRequest("FINANCIAL_ACTION_NOT_FOUND", "financial manager action is not registered")
    if action.get("mode") == "blocked":
        return RejectedRequest(
            "FINANCIAL_ACTION_BLOCKED",
            str(action.get("blocked_reason") or "action is blocked"),
            {"action": action, "reason": action.get("blocked_reason")},
        )
    if action.get("mode") != mode:
        if mode == "read_only":
            return RejectedRequest(
                "FINANCIAL_ACTION_REQUIRES_INTENT",
                "stateful financial actions must be created as ActionIntent",
                {"action": action, "required_endpoint": "/v1/finance/manager/intent"},
            )
        return RejectedRequest(
            "FINANCIAL_ACTION_READ_ONLY",
            "read-only financial actions do not create intents",
            {"action": action},
        )
    params = dict(action.get("default_params") or {})
    params.update(dict(payload.get("params") or {}))
    return FinancialRequest(action, params)


def prepare_financial_query(payload: dict[str, Any]) -> FinancialRequest | RejectedRequest:
    prepared = _prepare_action(payload, mode="read_only")
    if isinstance(prepared, RejectedRequest):
        return prepared
    action, params = prepared.action, prepared.arguments
    if not action.get("tool") and action.get("mcp_tool"):
        params = _manager_arguments(action, params)
    return FinancialRequest(action, params)


def _manager_arguments(action: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    mcp_action = str(action.get("mcp_action") or "").strip()
    if not mcp_action:
        return dict(params)
    payload = {key: value for key, value in dict(params).items() if key != "action"}
    return {**payload, "action": mcp_action, "params": payload}


def prepare_financial_intent(payload: dict[str, Any]) -> FinancialRequest | RejectedRequest:
    prepared = _prepare_action(payload, mode="stateful_intent")
    if isinstance(prepared, RejectedRequest):
        return prepared
    action, params = prepared.action, prepared.arguments
    intent_action = str(action.get("intent_action") or "")
    try:
        params = normalize_financial_confirmed_action_params(intent_action, params)
    except ValueError as exc:
        error_code = "FINANCIAL_ACTION_OUTSIDE_CONFIRMED_SCOPE"
        error = str(exc)
        if str(exc) == FINANCIAL_MANAGER_DRY_RUN_REQUIRED_ERROR:
            error_code = "FINANCIAL_MANAGER_DRY_RUN_REQUIRED"
            error = "financial manager confirmed action requires dry_run=true"
        return RejectedRequest(
            error_code,
            error,
            {"action": action, "params": params, "required_endpoint": "/v1/finance/manager/intent"},
        )
    intent_payload = tool_payload_with_request_context(
        {
            "action": intent_action,
            "params": params,
            "rationale": payload.get("rationale") or f"Financial Manager V1 intent for {action.get('label') or action.get('action_id')}",
            "user_id": payload.get("user_id"),
        },
        payload,
    )
    return FinancialRequest(action, intent_payload)
