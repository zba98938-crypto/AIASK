"""Workspace-scoped file mutations issued by matching agent tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...control_context import internal_control_context
from ..registered_tools import resolve_result
from .common import _execution_failed, _state_path_from_payload


_FILE_ACTION_TO_TOOL = {
    "write": "agent_file_write",
    "patch": "agent_file_patch",
    "checkpoint": "agent_file_checkpoint",
    "rollback": "agent_file_rollback",
}


def _file_scope_blocked(action: str, params: dict[str, Any], detail: str) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "target_tool": "file",
            "target_action": action,
            "params": dict(params or {}),
            "detail": detail,
        },
        "error": "confirmed file action is outside the ActionIntent file guard",
        "error_code": "FILE_INTENT_SCOPE_BLOCKED",
        "meta": {
            "side_effect": {
                "level": "filesystem_write",
                "target": str((params or {}).get("path") or (params or {}).get("checkpoint_id") or action),
                "confirmation_required": True,
                "idempotent": False,
            },
            "action_intent_guard": {
                "blocked": True,
                "reason": "file_intent_scope_mismatch",
            },
        },
    }


def _workspace_roots_from_file_payload(payload: dict[str, Any]) -> tuple[str, ...]:
    raw_roots = payload.pop("_workspace_roots", None)
    if not isinstance(raw_roots, list):
        raise ValueError("file intent is missing workspace roots")
    roots = tuple(str(item).strip() for item in raw_roots if str(item).strip())
    if not roots:
        raise ValueError("file intent has no workspace roots")
    return tuple(str(Path(root).expanduser().resolve()) for root in roots)


async def _execute_file(action: str, params: dict[str, Any]) -> dict[str, Any]:
    payload = dict(params or {})
    expected_tool = _FILE_ACTION_TO_TOOL.get(action)
    if not expected_tool:
        return _file_scope_blocked(action, payload, f"unsupported file action: {action}")
    created_by = str(payload.pop("_created_by_agent_file_tool", "") or "").strip()
    if created_by != expected_tool:
        return _file_scope_blocked(
            action,
            payload,
            "file ActionIntent execution requires an intent created by the matching agent_file_* tool",
        )
    try:
        state_path = _state_path_from_payload(payload)
        workspace_roots = _workspace_roots_from_file_payload(payload)
        from ...general_tools import build_general_tool_handlers
        from ...tools.policy import ToolPolicy

        handlers = build_general_tool_handlers(
            ToolPolicy("general_full", True, workspace_roots),
            state_path=state_path,
        )
        handler = handlers[expected_tool]
        with internal_control_context("action_intent.file_mutation"):
            return await resolve_result(handler(payload))
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="file")
