"""Plugin registration and invocation restricted to the originating tool."""

from __future__ import annotations

from typing import Any

from ...control_context import internal_control_context
from ...plugin_runtime import NativePluginManager
from .common import _execution_failed


def _plugin_scope_blocked(action: str, params: dict[str, Any], detail: str) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "target_tool": "plugin",
            "target_action": action,
            "params": dict(params or {}),
            "detail": detail,
        },
        "error": "confirmed plugin action is outside the ActionIntent plugin guard",
        "error_code": "PLUGIN_INTENT_SCOPE_BLOCKED",
        "meta": {
            "side_effect": {
                "level": "stateful",
                "target": str((params or {}).get("wrapped_name") or (params or {}).get("plugin") or action),
                "confirmation_required": True,
                "idempotent": False,
            },
            "action_intent_guard": {
                "blocked": True,
                "reason": "plugin_intent_scope_mismatch",
            },
        },
    }


async def _execute_plugin(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = dict(params or {})
        manager = NativePluginManager()
        if action == "set_enabled":
            data = {
                "plugin": manager.set_enabled(
                    str(payload.get("name") or ""),
                    bool(payload.get("enabled", True)),
                    description=payload.get("description"),
                )
            }
        elif action in {"enable", "disable"}:
            data = {
                "plugin": manager.set_enabled(
                    str(payload.get("name") or ""),
                    action == "enable",
                    description=payload.get("description"),
                )
            }
        elif action == "upsert":
            data = {
                "plugin": manager.update(
                    str(payload.get("name") or ""),
                    manifest=dict(payload.get("manifest") or {}),
                )
            }
        elif action in {"tool_call", "command_call"}:
            expected_kind = "command" if action == "command_call" else "tool"
            wrapped_name = str(payload.get("wrapped_name") or "").strip()
            created_by = str(payload.pop("_created_by_agent_plugin_tool", "") or "").strip()
            if not wrapped_name.startswith("agent_plugin_"):
                return _plugin_scope_blocked(action, payload, "plugin runner intent is missing a valid wrapped agent_plugin_* tool name")
            if created_by != wrapped_name:
                return _plugin_scope_blocked(
                    action,
                    payload,
                    "plugin runner ActionIntent execution requires an intent created by the matching agent_plugin_* tool",
                )
            if str(payload.get("kind") or expected_kind).strip() != expected_kind:
                return _plugin_scope_blocked(action, payload, f"plugin runner intent kind must be {expected_kind}")
            with internal_control_context("action_intent.plugin_runner"):
                data = {"plugin_call": await manager.call_tool(wrapped_name, dict(payload.get("arguments") or {}))}
        else:
            raise ValueError(f"unsupported plugin action: {action}")
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="plugin")
