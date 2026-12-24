from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..app.plugins import PluginGateway
from ..app.sessions import SessionRun
from ..route_auth import Auth
from ..sessions.utils import redact_audit_text
from .tools_catalog import build_tool_catalog_payload


def create_hermes_router(
    *,
    auth: Auth,
    sessions: SessionRun,
    plugin_gateway: PluginGateway,
) -> APIRouter:
    router = APIRouter()

    @router.get("/v1/hermes/toolsets")
    async def hermes_toolsets(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return plugin_gateway.hermes_toolsets_payload()

    @router.get("/v1/hermes/tools")
    async def hermes_tools(request: Request) -> dict[str, Any]:
        return build_tool_catalog_payload(auth.require_full(request), implementation="aiask_native")

    @router.get("/v1/hermes/config")
    async def hermes_config(request: Request) -> dict[str, Any]:
        return plugin_gateway.hermes_config_payload(auth.require_full(request))

    @router.get("/v1/hermes/sessions")
    async def hermes_sessions(
        request: Request,
        user_id: str | None = None,
        limit: int = 100,
        include_archived: bool = False,
    ) -> dict[str, Any]:
        auth.require_api(request)
        return sessions.hermes_sessions_payload(user_id=user_id, limit=limit, include_archived=include_archived)

    @router.post("/v1/hermes/sessions")
    async def hermes_session_create(request: Request) -> dict[str, Any]:
        auth.require_control(request)
        payload = dict(await request.json() or {})
        return sessions.hermes_session_create_payload(payload)

    @router.get("/v1/hermes/handoffs")
    async def hermes_handoffs(
        request: Request,
        user_id: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        include_completed: bool = False,
    ) -> dict[str, Any]:
        auth.require_full(request)
        return sessions.hermes_handoffs_payload(
            user_id=user_id,
            session_id=session_id,
            status=status,
            limit=limit,
            include_completed=include_completed,
        )

    @router.get("/v1/hermes/sessions/{session_id}/resume-context")
    async def hermes_session_resume_context(request: Request, session_id: str) -> dict[str, Any]:
        auth.require_full(request)
        try:
            return sessions.hermes_resume_context_payload(session_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, detail=redact_audit_text(exc)) from exc

    return router
