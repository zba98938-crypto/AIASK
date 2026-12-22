from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ..app.plugins import PluginGateway
from ..route_auth import Auth
from .action_intents import create_external_action_intent_payload


def create_learning_rl_router(
    *,
    auth: Auth,
    plugin_gateway: PluginGateway,
) -> APIRouter:
    router = APIRouter()

    @router.get("/v1/learning/status")
    async def learning_status_api(request: Request) -> dict[str, Any]:
        auth.require_full(request)
        return plugin_gateway.learning_loop().status()

    @router.get("/v1/learning/review")
    async def learning_review_api(request: Request, status: str | None = None, limit: int = 100) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "list", "data": plugin_gateway.learning_loop().review(status=status, limit=limit)}

    @router.post("/v1/learning/apply")
    async def learning_apply_api(request: Request) -> dict[str, Any]:
        auth.require_full(request)
        payload = dict(await request.json() or {})
        proposal_id = str(payload.get("proposal_id") or "")
        return create_external_action_intent_payload(
            intent_store=plugin_gateway.intent_store,
            session_store=plugin_gateway.session_store,
            action="learning.apply",
            params={"proposal_id": proposal_id},
            request_payload={**payload, "proposal_id": proposal_id},
            headers=request.headers,
            rationale=str(payload.get("rationale") or "Applying a learning proposal can write memory or skills and requires ActionIntent confirmation."),
            source_chain=["aiask_agent.server", "learning.apply.intent"],
            object_name="learning.apply_intent",
        )

    @router.get("/v1/rl/environments")
    async def rl_environments_api(request: Request) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "list", "data": plugin_gateway.rl_manager().list_environments()}

    @router.get("/v1/rl/config")
    async def rl_config_api(request: Request) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "rl.config", "data": plugin_gateway.rl_manager().current_config()}

    @router.patch("/v1/rl/config")
    async def rl_config_patch_api(request: Request) -> dict[str, Any]:
        auth.require_full(request)
        payload = dict(await request.json() or {})
        config = dict(payload.get("config") or payload.get("patch") or payload)
        return create_external_action_intent_payload(
            intent_store=plugin_gateway.intent_store,
            session_store=plugin_gateway.session_store,
            action="rl.edit_config",
            params={"config": config},
            request_payload={**payload, "config": config},
            headers=request.headers,
            rationale=str(payload.get("rationale") or "Editing RL configuration changes durable training state and requires ActionIntent confirmation."),
            source_chain=["aiask_agent.server", "rl.edit_config.intent"],
            object_name="rl.edit_config_intent",
        )

    @router.get("/v1/rl/runs")
    async def rl_runs_api(request: Request, limit: int = 100) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "list", "data": plugin_gateway.rl_manager().list_runs(limit=limit)}

    @router.post("/v1/rl/runs")
    async def rl_run_create_api(request: Request) -> dict[str, Any]:
        auth.require_full(request)
        payload = dict(await request.json() or {})
        return create_external_action_intent_payload(
            intent_store=plugin_gateway.intent_store,
            session_store=plugin_gateway.session_store,
            action="rl.start_training",
            params={
                "environment": payload.get("environment"),
                "config": dict(payload.get("config") or {}),
            },
            request_payload=payload,
            headers=request.headers,
            rationale=str(payload.get("rationale") or "Starting RL training can launch external processes and requires ActionIntent confirmation."),
            source_chain=["aiask_agent.server", "rl.start_training.intent"],
            object_name="rl.start_training_intent",
        )

    @router.get("/v1/rl/runs/{run_id}")
    async def rl_run_get_api(request: Request, run_id: str) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "rl.run", "data": plugin_gateway.rl_manager().check_status(run_id)}

    @router.post("/v1/rl/runs/{run_id}/stop")
    async def rl_run_stop_api(request: Request, run_id: str) -> dict[str, Any]:
        auth.require_full(request)
        raw = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        payload = dict(raw or {}) if isinstance(raw, dict) else {}
        return create_external_action_intent_payload(
            intent_store=plugin_gateway.intent_store,
            session_store=plugin_gateway.session_store,
            action="rl.stop_training",
            params={"run_id": run_id},
            request_payload={**payload, "run_id": run_id},
            headers=request.headers,
            rationale=str(payload.get("rationale") or "Stopping RL training controls a managed process and requires ActionIntent confirmation."),
            source_chain=["aiask_agent.server", "rl.stop_training.intent"],
            object_name="rl.stop_training_intent",
        )

    @router.get("/v1/rl/runs/{run_id}/results")
    async def rl_run_results_api(request: Request, run_id: str) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "rl.results", "data": plugin_gateway.rl_manager().results(run_id)}

    @router.get("/v1/rl/runs/{run_id}/logs")
    async def rl_run_logs_api(request: Request, run_id: str, max_bytes: int = 65536, tail: bool = True) -> dict[str, Any]:
        auth.require_full(request)
        return {"object": "rl.logs", "data": plugin_gateway.rl_manager().logs(run_id, max_bytes=max_bytes, tail=tail)}

    return router
