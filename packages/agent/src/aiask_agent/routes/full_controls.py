from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ..app.plugins import PluginGateway
from ..route_auth import Auth
from ..terminal_backends import list_backends


def create_full_controls_router(
    *,
    auth: Auth,
    plugin_gateway: PluginGateway,
) -> APIRouter:
    router = APIRouter()

    @router.get("/v1/processes")
    async def processes(request: Request, session_id: str | None = None, limit: int = 100) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "list", "data": plugin_gateway.process_list(session_id=session_id, limit=limit)}

    @router.get("/v1/terminal/backends")
    async def terminal_backends_api(request: Request) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "list", "data": list_backends()}

    @router.get("/v1/terminal/sessions")
    async def terminal_sessions_api(request: Request, limit: int = 200) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "list", "data": plugin_gateway.terminal_sessions(limit=limit)}

    @router.get("/v1/terminal/backends/{name}/sessions")
    async def terminal_backend_sessions_api(request: Request, name: str, limit: int = 200) -> dict[str, Any]:
        auth.require_full(request)
        backend = str(name or "local").strip().lower()
        data = [
            item
            for item in plugin_gateway.terminal_sessions(limit=limit)
            if str(item.get("backend") or "local") == backend
        ]
        return {"object": "list", "backend": backend, "data": data}

    @router.get("/v1/browser/sessions")
    async def browser_sessions(request: Request) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "list", "data": [{"name": "default", "provider": "playwright", "persistent": True}]}

    return router
