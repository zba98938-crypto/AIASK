from __future__ import annotations

from fastapi import FastAPI

from ..app_lifecycle import AgentAppLifecycle
from ..gateway_route_factories import GatewayRouteFactories
from ..intents import IntentExecutor
from ..quant_research import QuantResearchStore
from ..request_context import request_user_id_from_payload as _request_user_id_from_payload
from ..route_auth import Auth
from ..runtime import AgentRuntime

from .finance import FinanceResearch
from .models import ModelResponse
from .plugins import PluginGateway
from .resources import build_app_resources
from .routers import register_routers
from .sessions import SessionRun
from .transport import configure_transport


def create_app(
    *,
    runtime: AgentRuntime | None = None,
    intent_executor: IntentExecutor | None = None,
) -> FastAPI:
    factory = build_app_resources(runtime, intent_executor)
    runtime = factory.runtime
    full = factory.full_runtime_manager
    lifecycle = AgentAppLifecycle(runtime=runtime, full_runtime_manager=full)
    app = FastAPI(title="AIASK Agent", version="0.1.0", lifespan=lifecycle.lifespan)
    configure_transport(app)

    auth = Auth(
        runtime=runtime,
        build_full_runtime=full.build,
        request_user_id_from_payload=_request_user_id_from_payload,
    )
    sessions = SessionRun(runtime=runtime, intent_store=factory.intent_store)
    models = ModelResponse(runtime=runtime)
    finance = FinanceResearch(
        runtime=runtime,
        intent_store=factory.intent_store,
        quant_store=QuantResearchStore(runtime.session_store.path),
        authorizer=auth,
    )
    plugins = PluginGateway(
        runtime=runtime,
        authorizer=auth,
        full_runtime_manager=full,
        intent_store=factory.intent_store,
        quant_store=finance.quant_store,
        gateway=GatewayRouteFactories(runtime=runtime, daemon_getter=lifecycle.daemon),
        ai_status_payload=models.ai_status_payload,
    )
    register_routers(
        app, auth=auth, sessions=sessions, models=models, finance=finance, factory=factory, plugins=plugins
    )
    return app
