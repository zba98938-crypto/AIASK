"""Confirmed browser actions reuse an active full runtime."""

from __future__ import annotations

from typing import Any

from ...control_context import internal_control_context
from .common import _execution_failed


_BROWSER_ACTION_TO_TOOL = {
    "navigate": "agent_browser_navigate",
    "click": "agent_browser_click",
    "type": "agent_browser_type",
    "scroll": "agent_browser_scroll",
    "back": "agent_browser_back",
    "press": "agent_browser_press",
    "cdp": "agent_browser_cdp",
    "computer_use": "agent_computer_use",
}


def _browser_scope_blocked(action: str, params: dict[str, Any], detail: str) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "target_tool": "browser",
            "target_action": action,
            "params": dict(params or {}),
            "detail": detail,
        },
        "error": "confirmed browser action is outside the ActionIntent browser guard",
        "error_code": "BROWSER_INTENT_SCOPE_BLOCKED",
        "meta": {
            "side_effect": {
                "level": "browser_state",
                "target": str((params or {}).get("selector") or (params or {}).get("url") or (params or {}).get("method") or action),
                "confirmation_required": True,
                "idempotent": False,
            },
            "action_intent_guard": {
                "blocked": True,
                "reason": "browser_intent_scope_mismatch",
            },
        },
    }


async def _execute_browser(action: str, params: dict[str, Any], *, runtime: Any | None = None) -> dict[str, Any]:
    payload = dict(params or {})
    expected_tool = _BROWSER_ACTION_TO_TOOL.get(action)
    if not expected_tool:
        return _browser_scope_blocked(action, payload, f"unsupported browser action: {action}")
    created_by = str(payload.pop("_created_by_agent_browser_tool", "") or "").strip()
    if created_by != expected_tool:
        return _browser_scope_blocked(
            action,
            payload,
            "browser ActionIntent execution requires an intent created by the matching agent_browser_* tool",
        )
    if runtime is None:
        return _browser_scope_blocked(
            action,
            payload,
            "browser ActionIntent execution requires an active full runtime browser session",
        )
    try:
        with internal_control_context("action_intent.browser_automation"):
            return await runtime.tool_registry.call_tool(expected_tool, payload)
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="browser")
