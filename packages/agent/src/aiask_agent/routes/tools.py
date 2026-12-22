from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..app.audit import _is_read_only_desktop_tool, _metadata_allows_read_only_desktop_call
from ..app.plugins import PluginGateway
from ..route_auth import Auth
from ..tool_risk import read_only_desktop_result_guard


def create_tools_router(
    *,
    auth: Auth,
    plugin_gateway: PluginGateway,
) -> APIRouter:
    router = APIRouter()

    @router.post("/v1/tools/{tool_name}")
    async def tool_call_read_only(request: Request, tool_name: str) -> dict[str, Any]:
        auth.require_api(request)
        payload = await request.json()
        tool = plugin_gateway.runtime.tool_registry.get(tool_name)
        metadata = dict(getattr(tool, "metadata", {}) or {}) if tool else {}
        if not _metadata_allows_read_only_desktop_call(metadata, tool_name) and not _is_read_only_desktop_tool(tool_name):
            raise HTTPException(403, detail=f"tool is not available through the read-only desktop API: {tool_name}")
        return await plugin_gateway.audited_tool_call(
            plugin_gateway.runtime,
            tool_name,
            dict(payload or {}),
            request=request,
            metadata=metadata,
            source_chain=["aiask_agent.server", "desktop.read_only_tool"],
            result_guard=read_only_desktop_result_guard,
        )

    @router.post("/v1/hermes/admin/tools/{tool_name}")
    async def hermes_tool_call(request: Request, tool_name: str) -> dict[str, Any]:
        full = auth.require_full(request)
        payload = dict(await request.json() or {})
        tool = full.tool_registry.get(tool_name)
        metadata = dict(getattr(tool, "metadata", {}) or {}) if tool else {}
        return await plugin_gateway.audited_tool_call(
            full,
            tool_name,
            payload,
            request=request,
            metadata=metadata,
            source_chain=["aiask_agent.server", "hermes.admin_tool"],
        )

    return router
