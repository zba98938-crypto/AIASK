from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..app.factory import FactoryControl
from ..intents import public_intents
from ..route_auth import Auth
from ..sessions.utils import redact_audit_text


def create_intents_router(
    *,
    auth: Auth,
    factory: FactoryControl,
) -> APIRouter:
    router = APIRouter()

    @router.get("/intents")
    async def intent_list(request: Request, status: str | None = None, limit: int = 100) -> dict[str, Any]:
        auth.require_api(request)
        return {
            "object": "list",
            "data": public_intents(factory.intent_store.list(status=status, limit=limit)),
            "secrets_redacted": True,
        }

    @router.get("/intents/{intent_id}")
    async def intent_get(request: Request, intent_id: str) -> dict[str, Any]:
        auth.require_api(request)
        result = await factory.audited_domain_tool_call(
            "agent_action_intent_get",
            {"intent_id": intent_id},
            request=request,
            source_chain=["aiask_agent.server", "intent.api"],
        )
        if not result.get("success"):
            raise HTTPException(404, detail=redact_audit_text(result.get("error") or "intent not found"))
        return result

    @router.post("/intents")
    async def intent_create(request: Request) -> dict[str, Any]:
        auth.require_control(request)
        payload = dict(await request.json() or {})
        result = await factory.audited_domain_tool_call(
            "agent_action_intent_create",
            payload,
            request=request,
            source_chain=["aiask_agent.server", "intent.api"],
        )
        if not result.get("success"):
            raise HTTPException(400, detail=redact_audit_text(result.get("error") or "intent create failed"))
        return result

    @router.post("/intents/{intent_id}/confirm")
    async def intent_confirm(request: Request, intent_id: str) -> dict[str, Any]:
        auth.require_control(request)
        return await factory.intent_executor.confirm(intent_id)

    @router.post("/intents/{intent_id}/deny")
    async def intent_deny(request: Request, intent_id: str) -> dict[str, Any]:
        auth.require_control(request)
        payload = await request.json()
        return await factory.intent_executor.deny(intent_id, reason=payload.get("reason"))

    return router
