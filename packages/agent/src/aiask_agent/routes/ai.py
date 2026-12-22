from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..app.models import ModelResponse
from ..route_auth import Auth
from ..sessions.utils import redact_audit_text


def create_ai_router(
    *,
    auth: Auth,
    models: ModelResponse,
) -> APIRouter:
    router = APIRouter()

    @router.get("/v1/ai/status")
    async def ai_status(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return models.ai_status_payload()

    @router.get("/v1/ai/config")
    async def ai_config(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return models.ai_config_payload()

    @router.patch("/v1/ai/config")
    async def ai_config_save(request: Request) -> dict[str, Any]:
        auth.require_control(request)
        try:
            payload = dict(await request.json() or {})
            return await models.ai_config_save_payload(payload)
        except ValueError as exc:
            raise HTTPException(400, detail=redact_audit_text(exc)) from exc

    @router.post("/v1/ai/smoke")
    async def ai_smoke(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return await models.ai_smoke_payload(dict(await request.json() or {}))

    @router.get("/v1/ai/models")
    async def ai_models(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return await models.ai_models_payload()

    return router
