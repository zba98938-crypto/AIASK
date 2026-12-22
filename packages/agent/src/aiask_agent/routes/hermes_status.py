from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ..app.plugins import PluginGateway
from ..route_auth import Auth


def create_hermes_status_router(
    *,
    auth: Auth,
    plugin_gateway: PluginGateway,
) -> APIRouter:
    router = APIRouter()

    @router.get("/v1/hermes/status")
    async def hermes_status(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return plugin_gateway.hermes_status_payload()

    @router.get("/v1/hermes/readiness")
    async def hermes_readiness(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return plugin_gateway.hermes_readiness_payload()

    @router.get("/v1/financial-system/readiness")
    async def financial_readiness(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return await plugin_gateway.financial_readiness_payload()

    return router
