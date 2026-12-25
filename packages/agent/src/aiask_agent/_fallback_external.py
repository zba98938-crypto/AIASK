"""Full-mode plugin probes and MCP reads for the legacy HTTP transport."""

from __future__ import annotations

import asyncio
from typing import Any

from ._fallback_request import FallbackRequestHandler
from .mcp_client import MCPAggregator
from .mcp_payloads import mcp_action_error_payload
from .plugin_payloads import (
    missing_plugin_command,
    plugin_result_payload,
    plugin_self_test_payload,
    plugin_unavailable_payload,
    wrapped_plugin_name,
)
from .plugin_runtime import NativePluginManager


def serve_plugin_test(handler: FallbackRequestHandler, path: str, payload: dict[str, Any]) -> None:
    if not handler._require_full():
        return
    parts = path.strip("/").split("/")
    if len(parts) < 6 or parts[3] not in {"tools", "commands"}:
        handler._send_error_json(404, "not found", code="not_found")
        return

    name, member = parts[2], parts[4]
    kind = "tool" if parts[3] == "tools" else "command"
    manager = NativePluginManager()
    plugin = manager.get(name)
    if not plugin:
        if kind == "tool":
            handler._send_error_json(404, f"plugin not found: {name}", code="not_found")
        else:
            handler._send_json(200, missing_plugin_command(name, member))
        return
    if kind == "tool" and str(member or "").strip().lower() in {"", "__manifest__", "manifest", "self-test", "self_test"}:
        handler._send_json(200, plugin_self_test_payload(plugin, name))
        return

    wrapped = wrapped_plugin_name(plugin, name, member, kind=kind)
    collisions = [
        dict(definition)
        for item in list(manager.tool_name_collisions() or [])
        if str(item.get("name") or "") == wrapped
        for definition in list(item.get("definitions") or [])
    ]
    if collisions:
        failure = plugin_unavailable_payload(
            plugin, name=name, member=member, kind=kind, wrapped=wrapped, collisions=collisions
        )
        handler._send_json(200, failure)
        return
    full = handler._build_full_runtime()
    if full.tool_registry.get(wrapped) is None:
        failure = plugin_unavailable_payload(plugin, name=name, member=member, kind=kind, wrapped=wrapped)
        handler._send_json(200, failure)
        return
    result = asyncio.run(full.tool_registry.call_tool(wrapped, payload))
    handler._send_json(200, plugin_result_payload(object_name=f"plugin.{kind}_test", result=result))


def serve_mcp_read(handler: FallbackRequestHandler, action: str, payload: dict[str, Any]) -> None:
    if not handler._require_full():
        return
    server = str(payload.get("server") or "")
    try:
        if action == "resource":
            data = asyncio.run(MCPAggregator().read_resource(server, str(payload.get("uri") or "")))
        else:
            data = asyncio.run(
                MCPAggregator().get_prompt(
                    server, str(payload.get("prompt") or payload.get("name") or ""), dict(payload.get("arguments") or {})
                )
            )
        handler._send_json(200, {"object": f"mcp.{action}", "success": True, "data": data, "error": None})
    except Exception as exc:
        handler._send_json(200, mcp_action_error_payload(action=action, server_name=server, exc=exc))
