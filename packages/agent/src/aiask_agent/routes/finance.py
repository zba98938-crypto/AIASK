"""Neutral finance routes: quant research, financial manager, broker read-only.

Replaces ``/v1/desktop/quant/*``, ``/v1/desktop/financial-manager/*``,
``/v1/desktop/broker-readiness`` and ``/v1/desktop/broker/*``.

The broker resource endpoints return one resource each. They previously all
called the same full-snapshot payload, so ``/accounts``, ``/positions`` and
``/orders`` returned byte-identical bodies.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from ..adapters.quant import quant_presets
from ..app.factory import FactoryControl
from ..app.finance import FinanceResearch
from ..broker_readonly import normalize_provider
from ..route_auth import Auth
from ..tool_risk import read_only_desktop_result_guard


def create_finance_router(
    *,
    auth: Auth,
    finance: FinanceResearch,
    factory: FactoryControl,
) -> APIRouter:
    router = APIRouter()

    def _scoped_user(request: Request, user_id: str | None) -> str | None:
        return auth.require_user_scope(request, user_id) if user_id else None

    # ── quant research ────────────────────────────────────────────────────────

    @router.get("/v1/finance/quant/presets")
    async def quant_presets_get(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return quant_presets()

    @router.post("/v1/finance/quant/research-runs")
    async def quant_research_create(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        payload = dict(await request.json() or {})
        return await factory.audited_domain_tool_call(
            "agent_quant_research_run",
            payload,
            request=request,
            source_chain=["aiask_agent.server", "finance.quant_research"],
        )

    @router.get("/v1/finance/quant/research-runs/{research_id}")
    async def quant_research_get(request: Request, research_id: str) -> dict[str, Any]:
        auth.require_api(request)
        item = finance.quant_store.get(research_id)
        if item is None:
            raise HTTPException(404, detail=f"quant research run not found: {research_id}")
        return {"object": "aiask.quant_research_run", **item}

    @router.get("/v1/finance/quant/research-runs/{research_id}/report")
    async def quant_research_report(request: Request, research_id: str) -> dict[str, Any]:
        auth.require_api(request)
        report = finance.quant_store.report(research_id)
        if report is None:
            raise HTTPException(404, detail=f"quant research report not found: {research_id}")
        return report

    # ── financial manager ─────────────────────────────────────────────────────

    @router.get("/v1/finance/manager/catalog")
    async def financial_manager_catalog(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return finance.financial_catalog_payload()

    @router.get("/v1/finance/manager/status")
    async def financial_manager_status(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return await finance.financial_status_payload()

    @router.post("/v1/finance/manager/query")
    async def financial_manager_query(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        payload = dict(await request.json() or {})

        async def call_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            return await factory.audited_domain_tool_call(
                tool_name,
                arguments,
                request=request,
                source_chain=["aiask_agent.server", "finance.manager"],
                result_guard=read_only_desktop_result_guard,
            )

        return await finance.financial_query_payload(payload, tool_caller=call_tool)

    @router.post("/v1/finance/manager/intent")
    async def financial_manager_intent(request: Request) -> dict[str, Any]:
        auth.require_control(request)
        payload = dict(await request.json() or {})

        async def call_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            return await factory.audited_domain_tool_call(
                tool_name,
                arguments,
                request=request,
                source_chain=["aiask_agent.server", "finance.manager.intent"],
            )

        return await finance.financial_intent_payload(payload, tool_caller=call_tool)

    # ── broker (read-only) ────────────────────────────────────────────────────

    @router.get("/v1/finance/broker/readiness")
    async def broker_readiness(request: Request) -> dict[str, Any]:
        auth.require_api(request)
        return finance.broker_readiness_payload()

    @router.post("/v1/finance/broker/sync")
    async def broker_sync(request: Request) -> dict[str, Any]:
        auth.require_control(request)
        payload = dict(await request.json() or {})

        async def call_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            return await factory.audited_domain_tool_call(
                tool_name,
                arguments,
                request=request,
                source_chain=["aiask_agent.server", "finance.broker_readonly"],
                result_guard=read_only_desktop_result_guard,
            )

        return await finance.broker_sync_payload(payload, headers=request.headers, tool_caller=call_tool)

    @router.get("/v1/finance/broker/snapshot")
    async def broker_snapshot(
        request: Request,
        user_id: str | None = None,
        provider: str | None = None,
    ) -> dict[str, Any]:
        """Every broker resource at once, for callers that genuinely want all of them."""
        auth.require_api(request)
        return finance.broker_snapshot_payload(
            {"user_id": _scoped_user(request, user_id), "provider": provider}
        )

    @router.get("/v1/finance/broker/accounts")
    async def broker_accounts(
        request: Request,
        user_id: str | None = None,
        provider: str | None = None,
        limit: int = Query(20, ge=1, le=1000),
    ) -> dict[str, Any]:
        auth.require_api(request)
        return finance.broker_resource_payload(
            "accounts",
            {"user_id": _scoped_user(request, user_id), "provider": provider, "limit": limit},
        )

    @router.get("/v1/finance/broker/positions")
    async def broker_positions(
        request: Request,
        user_id: str | None = None,
        provider: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ) -> dict[str, Any]:
        auth.require_api(request)
        return finance.broker_resource_payload(
            "positions",
            {"user_id": _scoped_user(request, user_id), "provider": provider, "limit": limit},
        )

    @router.get("/v1/finance/broker/orders")
    async def broker_orders(
        request: Request,
        user_id: str | None = None,
        provider: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ) -> dict[str, Any]:
        auth.require_api(request)
        return finance.broker_resource_payload(
            "orders",
            {"user_id": _scoped_user(request, user_id), "provider": provider, "limit": limit},
        )

    @router.get("/v1/finance/broker/deals")
    async def broker_deals(
        request: Request,
        user_id: str | None = None,
        provider: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ) -> dict[str, Any]:
        auth.require_api(request)
        return finance.broker_resource_payload(
            "deals",
            {"user_id": _scoped_user(request, user_id), "provider": provider, "limit": limit},
        )

    @router.post("/v1/finance/broker/analytics/run")
    async def broker_analytics_run(request: Request) -> dict[str, Any]:
        auth.require_control(request)
        return finance.broker_analytics_payload(dict(await request.json() or {}))

    @router.get("/v1/finance/broker/analytics/latest")
    async def broker_analytics_latest(
        request: Request,
        user_id: str | None = None,
        provider: str | None = None,
    ) -> dict[str, Any]:
        auth.require_api(request)
        scoped_user_id = _scoped_user(request, user_id)
        latest = finance.runtime.session_store.latest_broker_analytics(
            user_id=scoped_user_id,
            provider=normalize_provider(provider) if provider else None,
        )
        return {
            "object": "aiask.broker_readonly.analytics",
            "success": True,
            "data": {"analytics": latest},
            "error": None,
            "error_code": None,
            "read_only": True,
            "live_trading_enabled": False,
            "secrets_redacted": True,
            "source_chain": ["aiask_agent.broker_readonly"],
        }

    return router


__all__ = ["create_finance_router"]
