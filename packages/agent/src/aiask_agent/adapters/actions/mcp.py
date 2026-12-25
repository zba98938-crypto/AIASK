"""ACP and MCP server configuration, discovery and authorization actions."""

from __future__ import annotations

from typing import Any

from ...acp import ACPManager
from ...mcp_client import MCPAggregator
from ...mcp_payloads import classify_mcp_error
from .common import _execution_failed


async def _execute_acp(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = dict(params or {})
        manager = ACPManager()
        if action == "register_mcp_server":
            data = manager.register_server(payload)
        elif action == "remove_mcp_server":
            data = manager.remove_server(str(payload.get("name") or ""))
        else:
            raise ValueError(f"unsupported ACP action: {action}")
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="acp")


async def _execute_mcp(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = dict(params or {})
        manager = MCPAggregator()
        if action in {"server_upsert", "server_update"}:
            payload_to_save = dict(payload)
            if action == "server_update":
                name = str(payload.get("name") or "")
                current = dict(manager._server_by_name(name))
                payload_to_save = {**current, **payload, "name": name}
            data = {
                "server": manager.register_client_server(
                    name=str(payload_to_save.get("name") or ""),
                    transport=payload_to_save.get("transport") or ("stdio" if payload_to_save.get("command") else "streamable_http"),
                    url=payload_to_save.get("url"),
                    command=payload_to_save.get("command"),
                    args=payload_to_save.get("args"),
                    domain=payload_to_save.get("domain"),
                    tools=payload_to_save.get("tools"),
                    resources=payload_to_save.get("resources"),
                    prompts=payload_to_save.get("prompts"),
                    oauth=payload_to_save.get("oauth"),
                    headers_from_env=payload_to_save.get("headers_from_env"),
                    enabled=bool(payload_to_save.get("enabled", True)),
                    description=payload_to_save.get("description"),
                )
            }
        elif action == "server_remove":
            name = str(payload.get("name") or "")
            removed = manager.remove_server(name)
            if not removed:
                raise ValueError(f"MCP server not found: {name}")
            data = {"id": name, "deleted": bool(removed)}
        elif action == "register_local":
            data = manager.register_local_server(
                name=payload.get("name"),
                url=payload.get("url"),
                transport=payload.get("transport"),
                domain=payload.get("domain"),
            )
        elif action == "discover_update":
            server_name = str(payload.get("server") or "")
            try:
                data = await manager.discover_and_update(server_name)
            except Exception as exc:
                error_code, detail = classify_mcp_error(exc)
                try:
                    auth = manager.auth_readiness(server_name)
                except Exception:
                    auth = {}
                discovery_status = "auth_missing" if error_code == "MCP_DISCOVERY_AUTH_REQUIRED" else "discovery_failed"
                return {
                    "success": False,
                    "data": {
                        "server": server_name,
                        "configured": False,
                        "discovery_status": discovery_status,
                        "detail": detail,
                        **dict(auth or {}),
                    },
                    "error": detail,
                    "error_code": error_code,
                }
        elif action == "oauth_callback":
            data = manager.oauth_callback(
                str(payload.get("server") or ""),
                dict(payload.get("token") or payload),
            )
        else:
            raise ValueError(f"unsupported MCP action: {action}")
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="mcp")
