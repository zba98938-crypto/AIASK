from __future__ import annotations

from typing import Any

from .. import homeassistant as ha_native

from .actions import ActionGuards, _envelope


def build_homeassistant_handlers(
    *,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def ha_list_entities(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            data = ha_native.list_entities(domain=arguments.get("domain"), area=arguments.get("area"))
            return _envelope(bool(data.get("configured", True)), data=data, error=None if data.get("configured", True) else "Home Assistant is not configured", tool_name="agent_ha_list_entities")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_ha_list_entities")

    async def ha_get_state(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            data = ha_native.get_state(str(arguments.get("entity_id") or ""))
            return _envelope(bool(data.get("configured", True)), data=data, error=None if data.get("configured", True) else "Home Assistant is not configured", tool_name="agent_ha_get_state")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_ha_get_state")

    async def ha_list_services(_: dict[str, Any]) -> dict[str, Any]:
        try:
            data = ha_native.list_services()
            return _envelope(bool(data.get("configured", True)), data=data, error=None if data.get("configured", True) else "Home Assistant is not configured", tool_name="agent_ha_list_services")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_ha_list_services")

    async def ha_list_events(_: dict[str, Any]) -> dict[str, Any]:
        try:
            data = ha_native.list_events()
            return _envelope(bool(data.get("configured", True)), data=data, error=None if data.get("configured", True) else "Home Assistant is not configured", tool_name="agent_ha_list_events")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_ha_list_events")

    async def ha_list_registry(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            data = ha_native.list_registry(str(arguments.get("kind") or "entity"))
            return _envelope(bool(data.get("configured", True)), data=data, error=None if data.get("configured", True) else "Home Assistant is not configured", tool_name="agent_ha_list_registry")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_ha_list_registry")

    async def ha_call_service(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_ha_call_service"
        try:
            params = ha_native.normalize_service_call(
                domain=str(arguments.get("domain") or ""),
                service=str(arguments.get("service") or ""),
                entity_id=arguments.get("entity_id"),
                data=dict(arguments.get("data") or {}),
            )
            rationale = str(arguments.get("rationale") or "Home Assistant service calls can change physical device state.")
            return guards.require(
                tool_name=tool,
                action="homeassistant.call_service",
                params={**params, "rationale": rationale},
                rationale=rationale,
                error="Home Assistant service calls require ActionIntent confirmation",
                level="physical_state_change",
                target=f"{params['domain']}.{params['service']}",
                ttl_seconds=arguments.get("ttl_seconds"),
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="physical_state_change", idempotent=False)

    return {
        "agent_ha_list_entities": ha_list_entities,
        "agent_ha_get_state": ha_get_state,
        "agent_ha_list_services": ha_list_services,
        "agent_ha_list_events": ha_list_events,
        "agent_ha_list_registry": ha_list_registry,
        "agent_ha_call_service": ha_call_service,
    }
