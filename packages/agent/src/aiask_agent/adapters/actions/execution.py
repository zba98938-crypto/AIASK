"""Terminal, process and code execution under a matching confirmed intent."""

from __future__ import annotations

from typing import Any

from ...control_context import internal_control_context
from .common import _execution_failed


_PROCESS_ACTION_TO_TOOL = {
    "kill": "agent_process",
    "wait": "agent_process",
    "watch": "agent_process",
}


def _execution_scope_blocked(
    *,
    target_tool: str,
    action: str,
    params: dict[str, Any],
    level: str,
    detail: str,
    error_code: str,
) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "target_tool": target_tool,
            "target_action": action,
            "params": dict(params or {}),
            "detail": detail,
        },
        "error": f"confirmed {target_tool} action is outside the ActionIntent execution guard",
        "error_code": error_code,
        "meta": {
            "side_effect": {
                "level": level,
                "target": str(
                    (params or {}).get("process_id")
                    or (params or {}).get("cwd")
                    or (params or {}).get("command")
                    or action
                ),
                "confirmation_required": True,
                "idempotent": False,
            },
            "action_intent_guard": {
                "blocked": True,
                "reason": f"{target_tool}_intent_scope_mismatch",
            },
        },
    }


async def _execute_terminal(action: str, params: dict[str, Any], *, runtime: Any | None = None) -> dict[str, Any]:
    payload = dict(params or {})
    if action != "run":
        return _execution_scope_blocked(
            target_tool="terminal",
            action=action,
            params=payload,
            level="process_execution",
            detail=f"unsupported terminal action: {action}",
            error_code="TERMINAL_INTENT_SCOPE_BLOCKED",
        )
    created_by = str(payload.pop("_created_by_agent_terminal_tool", "") or "").strip()
    if created_by != "agent_terminal":
        return _execution_scope_blocked(
            target_tool="terminal",
            action=action,
            params=payload,
            level="process_execution",
            detail="terminal ActionIntent execution requires an intent created by agent_terminal",
            error_code="TERMINAL_INTENT_SCOPE_BLOCKED",
        )
    if runtime is None:
        return _execution_scope_blocked(
            target_tool="terminal",
            action=action,
            params=payload,
            level="process_execution",
            detail="terminal ActionIntent execution requires an active full runtime",
            error_code="TERMINAL_INTENT_SCOPE_BLOCKED",
        )
    payload.pop("_state_path", None)
    payload.pop("_workspace_roots", None)
    try:
        with internal_control_context("action_intent.terminal_execution"):
            return await runtime.tool_registry.call_tool("agent_terminal", payload)
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="terminal")


async def _execute_process(action: str, params: dict[str, Any], *, runtime: Any | None = None) -> dict[str, Any]:
    payload = dict(params or {})
    expected_tool = _PROCESS_ACTION_TO_TOOL.get(action)
    if not expected_tool:
        return _execution_scope_blocked(
            target_tool="process",
            action=action,
            params=payload,
            level="process_control",
            detail=f"unsupported process action: {action}",
            error_code="PROCESS_INTENT_SCOPE_BLOCKED",
        )
    created_by = str(payload.pop("_created_by_agent_process_tool", "") or "").strip()
    if created_by != expected_tool:
        return _execution_scope_blocked(
            target_tool="process",
            action=action,
            params=payload,
            level="process_control",
            detail="process ActionIntent execution requires an intent created by agent_process",
            error_code="PROCESS_INTENT_SCOPE_BLOCKED",
        )
    if runtime is None:
        return _execution_scope_blocked(
            target_tool="process",
            action=action,
            params=payload,
            level="process_control",
            detail="process ActionIntent execution requires an active full runtime",
            error_code="PROCESS_INTENT_SCOPE_BLOCKED",
        )
    payload.pop("_state_path", None)
    payload.pop("_workspace_roots", None)
    payload["action"] = action
    try:
        with internal_control_context("action_intent.process_control"):
            return await runtime.tool_registry.call_tool(expected_tool, payload)
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="process")


async def _execute_code(action: str, params: dict[str, Any], *, runtime: Any | None = None) -> dict[str, Any]:
    payload = dict(params or {})
    if action != "execute_python":
        return _execution_scope_blocked(
            target_tool="code",
            action=action,
            params=payload,
            level="code_execution",
            detail=f"unsupported code action: {action}",
            error_code="CODE_INTENT_SCOPE_BLOCKED",
        )
    created_by = str(payload.pop("_created_by_agent_code_tool", "") or "").strip()
    if created_by != "agent_execute_python":
        return _execution_scope_blocked(
            target_tool="code",
            action=action,
            params=payload,
            level="code_execution",
            detail="code ActionIntent execution requires an intent created by agent_execute_python",
            error_code="CODE_INTENT_SCOPE_BLOCKED",
        )
    if runtime is None:
        return _execution_scope_blocked(
            target_tool="code",
            action=action,
            params=payload,
            level="code_execution",
            detail="code ActionIntent execution requires an active full runtime",
            error_code="CODE_INTENT_SCOPE_BLOCKED",
        )
    payload.pop("_state_path", None)
    payload.pop("_workspace_roots", None)
    try:
        with internal_control_context("action_intent.code_execution"):
            return await runtime.tool_registry.call_tool("agent_execute_python", payload)
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="code")
