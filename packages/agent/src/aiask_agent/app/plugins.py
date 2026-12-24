from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable

from fastapi import HTTPException, Request

from ..capabilities_payloads import capabilities_payload_for_runtime as _desktop_capabilities_payload_for_runtime
from ..control_context import internal_control_context
from ..gateway_route_factories import GatewayRouteFactories
from ..hermes_payloads import (
    financial_readiness_payload_for_runtime as _financial_readiness_payload_for_runtime,
    hermes_readiness_payload_for_runtime as _hermes_readiness_payload_for_runtime,
    hermes_status_payload_for_runtime as _hermes_status_payload_for_runtime,
)
from ..intents import ActionIntentStore
from ..learning_loop import LearningLoop
from ..process_registry import ProcessRegistry
from ..quant_research import QuantResearchStore
from ..rl_atropos import RLAtroposManager
from ..route_auth import (
    Auth,
    control_token_configured as _control_token_configured,
    hermes_full_enabled as _hermes_full_enabled,
)
from ..runtime import AgentRuntime
from ..runtime.factories import FullRuntimeManager
from ..sessions.store import AgentSessionStore
from ..sessions.utils import sanitize_public_response
from ..terminal_backends import sessions as terminal_backend_sessions
from ..tools.policy import GENERAL_FULL_TOOLSET

from .audit import _audited_runtime_tool_call


def _public_full_tool_result(value: Any) -> dict[str, Any]:
    payload = sanitize_public_response(value, max_depth=12, max_items=500, max_text=4000)
    if isinstance(payload, dict):
        payload["secrets_redacted"] = True
        return payload
    return {"success": False, "data": None, "error": "tool returned invalid payload", "secrets_redacted": True}


@dataclass(frozen=True, slots=True)
class PluginGateway:
    runtime: AgentRuntime
    authorizer: Auth
    full_runtime_manager: FullRuntimeManager
    intent_store: ActionIntentStore
    quant_store: QuantResearchStore
    gateway: GatewayRouteFactories
    ai_status_payload: Callable[[], dict[str, Any]]

    @property
    def session_store(self) -> AgentSessionStore:
        return self.runtime.session_store

    def process_list(self, **kwargs: Any) -> list[dict[str, Any]]:
        return ProcessRegistry(self.runtime.session_store.path).list(**kwargs)

    def terminal_sessions(self, **kwargs: Any) -> list[dict[str, Any]]:
        return terminal_backend_sessions(state_path=self.runtime.session_store.path, **kwargs)

    def learning_loop(self) -> LearningLoop:
        store = self.runtime.session_store
        return LearningLoop(session_store=store, state_path=store.path)

    def rl_manager(self) -> RLAtroposManager:
        return RLAtroposManager(self.runtime.session_store.path)

    async def audited_tool_call(
        self,
        selected: AgentRuntime,
        tool_name: str,
        payload: dict[str, Any],
        *,
        request: Request,
        metadata: dict[str, Any] | None = None,
        source_chain: list[str] | None = None,
        result_guard: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return await _audited_runtime_tool_call(
            selected,
            tool_name,
            dict(payload or {}),
            headers=request.headers,
            metadata=metadata,
            source_chain=source_chain,
            result_guard=result_guard,
        )

    async def full_tool_call(self, request: Request, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        full = self.authorizer.require_full(request)
        tool = full.tool_registry.get(tool_name)
        with internal_control_context("fastapi.full_tool_call"):
            result = await _audited_runtime_tool_call(
                full,
                tool_name,
                dict(arguments or {}),
                headers=request.headers,
                metadata=dict(getattr(tool, "metadata", {}) or {}) if tool else {},
                source_chain=["aiask_agent.server", "full_tool_call"],
            )
        public_result = _public_full_tool_result(result)
        if not public_result.get("success"):
            raise HTTPException(400, detail=public_result.get("error") or "tool failed")
        return public_result

    def hermes_readiness_payload(self) -> dict[str, Any]:
        return _hermes_readiness_payload_for_runtime(
            self.runtime,
            build_full_runtime=self.full_runtime_manager.build,
            hermes_full_enabled=_hermes_full_enabled,
        )

    def hermes_status_payload(self) -> dict[str, Any]:
        return _hermes_status_payload_for_runtime(
            self.runtime,
            build_full_runtime=self.full_runtime_manager.build,
            hermes_full_enabled=_hermes_full_enabled,
            full_runtime_active=self.full_runtime_manager.active,
        )

    async def financial_readiness_payload(self) -> dict[str, Any]:
        return await _financial_readiness_payload_for_runtime(
            self.runtime,
            build_full_runtime=self.full_runtime_manager.build,
            hermes_full_enabled=_hermes_full_enabled,
            current_full_runtime=self.full_runtime_manager.current,
            control_token_configured=_control_token_configured(),
            ai_status=self.ai_status_payload(),
            intent_store=self.intent_store,
        )

    def hermes_toolsets_payload(self) -> dict[str, Any]:
        return {
            "object": "list",
            "active": "finance_safe",
            "data": [
                {"name": "finance_safe", "implementation": "aiask_native", "default": True},
                {
                    "name": "hermes_full",
                    "implementation": "aiask_native",
                    "enabled": _hermes_full_enabled(),
                    "toolset": GENERAL_FULL_TOOLSET,
                },
            ],
        }

    def hermes_config_payload(self, full: AgentRuntime) -> dict[str, Any]:
        return {
            "object": "aiask.hermes_config",
            "home": os.getenv("AIASK_AGENT_HOME", ""),
            "toolset": full.tool_registry.policy_engine.toolset,
            "workspace_roots": list(full.tool_registry.policy_engine.policy.workspace_roots),
            "secrets_redacted": True,
        }

    async def capabilities_payload(self, request: Request) -> dict[str, Any]:
        return await _desktop_capabilities_payload_for_runtime(
            self.runtime,
            request,
            build_full_runtime=self.full_runtime_manager.build,
            current_full_runtime=self.full_runtime_manager.current,
            full_authorized=self.authorizer.full_authorized,
            control_authorized=self.authorizer.control_authorized,
            hermes_full_enabled=_hermes_full_enabled,
            hermes_readiness_payload=self.hermes_readiness_payload,
            quant_store=self.quant_store,
            ai_status_payload=self.ai_status_payload,
            intent_store=self.intent_store,
        )
