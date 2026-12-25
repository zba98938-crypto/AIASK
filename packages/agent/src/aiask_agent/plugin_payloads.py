from __future__ import annotations

from typing import Any

from .plugin_runtime import _safe_slug
from .sessions.utils import redact_audit_text, sanitize_for_audit


def plugin_tools(plugin: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(item) for item in list(plugin.get("tools") or []) if isinstance(item, dict) and item.get("name")]


def public_plugin_test_payload(
    *,
    object_name: str,
    success: bool,
    data: Any,
    error: Any = None,
    error_code: str | None = None,
) -> dict[str, Any]:
    payload = {
        "object": object_name,
        "success": bool(success),
        "data": sanitize_for_audit(data, max_depth=6, max_items=120, max_text=2000),
        "error": redact_audit_text(error) if error is not None else None,
        "secrets_redacted": True,
    }
    if error_code:
        payload["error_code"] = error_code
    return payload


def plugin_self_test_payload(plugin: dict[str, Any], name: str) -> dict[str, Any]:
    tools = plugin_tools(plugin)
    commands = [dict(item) for item in list(plugin.get("commands") or []) if isinstance(item, dict) and item.get("name")]
    return {
        "object": "plugin.tool_test",
        "success": True,
        "data": {
            "plugin": str(plugin.get("name") or name),
            "test_type": "manifest",
            "enabled": bool(plugin.get("enabled")),
            "manifest_valid": True,
            "tools_count": len(tools),
            "commands_count": len(commands),
            "hooks_count": len(list(plugin.get("hooks") or [])),
            "available_tools": [str(item.get("name") or "") for item in tools],
            "available_commands": [str(item.get("name") or "") for item in commands],
            "note": "plugin manifest is readable; no executable tool runner is required for this self-test",
        },
        "error": None,
        "secrets_redacted": True,
    }


def wrapped_plugin_name(plugin: dict[str, Any], fallback: str, raw_name: str, *, kind: str) -> str:
    plugin_name = _safe_slug(str(plugin.get("name") or fallback)).replace("-", "_")
    tool_name = _safe_slug(raw_name).replace("-", "_")
    if kind == "command":
        return f"agent_plugin_{plugin_name}_command_{tool_name}"
    return f"agent_plugin_{plugin_name}_{tool_name}"


def plugin_result_payload(*, object_name: str, result: dict[str, Any]) -> dict[str, Any]:
    payload = dict(result or {})
    return public_plugin_test_payload(
        object_name=object_name,
        success=payload.get("success") is not False,
        data=payload.get("data"),
        error=payload.get("error"),
        error_code=payload.get("error_code"),
    )


def plugin_unavailable_payload(
    plugin: dict[str, Any],
    *,
    name: str,
    member: str,
    kind: str,
    wrapped: str,
    collisions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Keep tool and command diagnostics distinct on both HTTP transports."""
    data = {"plugin": str(plugin.get("name") or name) if kind == "tool" else name, kind: member}
    if collisions:
        data.update(wrapped_name=wrapped, collisions=collisions)
        error = f"plugin {kind} wrapper name collision for {wrapped}"
        code = f"PLUGIN_{kind.upper()}_NAME_COLLISION"
    else:
        if kind == "tool":
            data["available_tools"] = [str(item.get("name") or "") for item in plugin_tools(plugin)]
        error = f"plugin {kind} is not configured: {wrapped}"
        code = f"PLUGIN_{kind.upper()}_NOT_CONFIGURED"
    return public_plugin_test_payload(
        object_name=f"plugin.{kind}_test",
        success=False,
        data={**data, "configured": False},
        error=error,
        error_code=code,
    )


def missing_plugin_command(name: str, command: str) -> dict[str, Any]:
    return public_plugin_test_payload(
        object_name="plugin.command_test",
        success=False,
        data={"plugin": name, "command": command, "configured": False},
        error=f"plugin not found: {name}",
        error_code="PLUGIN_COMMAND_NOT_CONFIGURED",
    )
