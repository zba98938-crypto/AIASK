from __future__ import annotations

from typing import Any

from ..control_context import control_context_active
from ..plugin_runtime import NativePluginManager

from .actions import ActionGuards, _envelope


def build_plugins_handlers(
    *,
    plugins: NativePluginManager,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def plugin_list(_: dict[str, Any]) -> dict[str, Any]:
        return _envelope(True, data={"plugins": plugins.list()}, tool_name="agent_plugin_list")

    async def plugin_set_enabled(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if not control_context_active():
                return guards.capability(
                    tool_name="agent_plugin_set_enabled",
                    action="plugin.set_enabled",
                    params=dict(arguments or {}),
                    level="stateful",
                    target=str(arguments.get("name") or "plugin"),
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            item = plugins.set_enabled(
                str(arguments.get("name") or ""),
                bool(arguments.get("enabled", True)),
                description=arguments.get("description"),
            )
            return _envelope(
                True,
                data={"plugin": item},
                tool_name="agent_plugin_set_enabled",
                level="stateful",
                target=item["name"],
                idempotent=False,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_plugin_set_enabled", level="stateful", idempotent=False)

    async def plugin_manage(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_plugin_manage"
        action = str(arguments.get("action") or "list").strip().lower()
        try:
            if action in {"enable", "disable", "upsert"} and not control_context_active():
                return guards.capability(
                    tool_name=tool,
                    action=f"plugin.{action}",
                    params=dict(arguments or {}),
                    level="stateful",
                    target=str(arguments.get("name") or "plugins"),
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            if action == "list":
                data = {"plugins": plugins.list()}
                level = "read_only"
            elif action == "inspect":
                data = {"plugin": plugins.get(str(arguments.get("name") or ""))}
                level = "read_only"
            elif action in {"enable", "disable"}:
                data = {"plugin": plugins.set_enabled(str(arguments.get("name") or ""), action == "enable", description=arguments.get("description"))}
                level = "stateful"
            elif action == "upsert":
                data = {"plugin": plugins.update(str(arguments.get("name") or ""), manifest=dict(arguments.get("manifest") or {}))}
                level = "stateful"
            else:
                raise ValueError(f"unsupported plugin action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, target=str(arguments.get("name") or "plugins"), idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    return {
        "agent_plugin_list": plugin_list,
        "agent_plugin_set_enabled": plugin_set_enabled,
        "agent_plugin_manage": plugin_manage,
    }
