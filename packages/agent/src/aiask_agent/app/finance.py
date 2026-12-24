from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Request

from ..financial_payloads import (
    broker_accounts_payload_for_runtime as _broker_accounts_payload_for_runtime,
    broker_analytics_payload_for_runtime as _broker_analytics_payload_for_runtime,
    broker_readiness_payload_for_runtime as _broker_readiness_payload_for_runtime,
    broker_resource_payload_for_runtime as _broker_resource_payload_for_runtime,
    broker_sync_payload_for_runtime as _broker_sync_payload_for_runtime,
    financial_catalog_payload_for_runtime as _financial_catalog_payload_for_runtime,
    financial_intent_payload_for_runtime as _financial_intent_payload_for_runtime,
    financial_query_payload_for_runtime as _financial_query_payload_for_runtime,
    financial_status_payload_for_runtime as _financial_status_payload_for_runtime,
)
from ..intents import ActionIntentStore
from ..models.settings import ai_status_payload_for_runtime as _ai_status_payload_for_runtime
from ..quant_research import QuantResearchStore
from ..route_auth import Auth
from ..runtime import AgentRuntime
from ..settings_payloads import (
    agent_endpoint as _agent_endpoint,
    data_status_payload_for_runtime as _desktop_data_status_payload_for_runtime,
    data_sync_plan_payload_for_runtime as _desktop_data_sync_plan_payload_for_runtime,
    settings_status_payload_for_runtime as _desktop_settings_status_payload_builder,
)


@dataclass(frozen=True, slots=True)
class FinanceResearch:
    runtime: AgentRuntime
    intent_store: ActionIntentStore
    quant_store: QuantResearchStore
    authorizer: Auth

    def settings_status_payload(self, request: Request | None = None) -> dict[str, Any]:
        control_ok = False
        control_reason = None
        if request is not None:
            control_ok, control_reason = self.authorizer.control_authorized(request)
        return _desktop_settings_status_payload_builder(
            self.runtime,
            ai_status_payload=_ai_status_payload_for_runtime,
            endpoint=_agent_endpoint(),
            control_authorized=control_ok,
            control_reason=control_reason,
        )

    async def data_status_payload(self, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return await _desktop_data_status_payload_for_runtime(self.runtime, arguments)

    async def data_sync_plan_payload(self, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return await _desktop_data_sync_plan_payload_for_runtime(self.runtime, arguments)

    def financial_catalog_payload(self) -> dict[str, Any]:
        return _financial_catalog_payload_for_runtime(self.runtime)

    async def financial_status_payload(self) -> dict[str, Any]:
        return await _financial_status_payload_for_runtime(
            self.runtime,
            intent_store=self.intent_store,
        )

    async def financial_query_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return await _financial_query_payload_for_runtime(self.runtime, payload, **kwargs)

    async def financial_intent_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return await _financial_intent_payload_for_runtime(self.runtime, payload, **kwargs)

    def broker_readiness_payload(self) -> dict[str, Any]:
        return _broker_readiness_payload_for_runtime(self.runtime)

    async def broker_sync_payload(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return await _broker_sync_payload_for_runtime(self.runtime, payload, **kwargs)

    def broker_snapshot_payload(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return _broker_accounts_payload_for_runtime(self.runtime, payload)

    def broker_resource_payload(self, resource: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return _broker_resource_payload_for_runtime(self.runtime, resource, payload)

    def broker_analytics_payload(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return _broker_analytics_payload_for_runtime(self.runtime, payload)
