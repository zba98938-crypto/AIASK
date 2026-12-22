from __future__ import annotations

from fastapi import FastAPI

from ..route_auth import Auth
from ..routes.ai import create_ai_router
from ..routes.approvals import create_approvals_router
from ..routes.connectors import create_connectors_router
from ..routes.data_settings import create_data_settings_router
from ..routes.finance import create_finance_router
from ..routes.full_controls import create_full_controls_router
from ..routes.gateway import create_gateway_router
from ..routes.health import create_health_router
from ..routes.hermes import create_hermes_router
from ..routes.hermes_status import create_hermes_status_router
from ..routes.intents import create_intents_router
from ..routes.jobs import create_jobs_router
from ..routes.learning_rl import create_learning_rl_router
from ..routes.mcp import create_mcp_router
from ..routes.plugins_skills import create_plugins_skills_router
from ..routes.removed import create_removed_routes_router
from ..routes.research import create_research_router
from ..routes.responses import create_responses_router
from ..routes.run_control import create_run_control_router
from ..routes.run_history import create_run_history_router
from ..routes.tools import create_tools_router
from ..routes.users import create_users_router
from ..routes.webhooks import create_webhooks_router
from ..routes.workbench import create_workbench_router
from ..routes.ws import create_ws_router

from .factory import FactoryControl
from .finance import FinanceResearch
from .models import ModelResponse
from .plugins import PluginGateway
from .sessions import SessionRun


def register_routers(
    app: FastAPI,
    *,
    auth: Auth,
    sessions: SessionRun,
    models: ModelResponse,
    finance: FinanceResearch,
    factory: FactoryControl,
    plugins: PluginGateway,
) -> None:
    app.include_router(create_health_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_data_settings_router(auth=auth, finance=finance))
    app.include_router(create_users_router(auth=auth, sessions=sessions))
    app.include_router(create_finance_router(auth=auth, finance=finance, factory=factory))
    app.include_router(create_research_router(auth=auth, factory=factory))
    app.include_router(create_workbench_router(auth=auth, sessions=sessions))
    app.include_router(create_ai_router(auth=auth, models=models))
    app.include_router(create_responses_router(auth=auth, sessions=sessions, models=models))
    app.include_router(create_run_history_router(auth=auth, sessions=sessions))
    app.include_router(create_ws_router(sessions=sessions))
    app.include_router(create_run_control_router(auth=auth, sessions=sessions))
    app.include_router(create_intents_router(auth=auth, factory=factory))
    app.include_router(create_approvals_router(auth=auth, factory=factory))
    app.include_router(create_jobs_router(auth=auth, sessions=sessions))
    app.include_router(create_tools_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_hermes_status_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_hermes_router(auth=auth, sessions=sessions, plugin_gateway=plugins))
    app.include_router(create_full_controls_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_plugins_skills_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_mcp_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_learning_rl_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_gateway_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_connectors_router(auth=auth, plugin_gateway=plugins))
    app.include_router(create_webhooks_router(auth=auth, plugin_gateway=plugins))
    # Register the catch-all after every real endpoint.
    app.include_router(create_removed_routes_router())
