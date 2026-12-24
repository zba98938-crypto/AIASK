from __future__ import annotations

from typing import Any

from ..control_context import control_context_active
from ..gateway import GatewayChannelDirectoryStore, GatewayRuntime
from ..numeric import bounded_int

from .actions import ActionGuards, _envelope


def _gateway_delivery_params(arguments: dict[str, Any], *, default_platform: str = "local") -> dict[str, Any]:
    return {
        "platform": str(arguments.get("platform") or default_platform),
        "target": str(arguments.get("target") or ""),
        "message": str(arguments.get("message") or ""),
        "thread_id": arguments.get("thread_id"),
        "session_id": arguments.get("session_id"),
        "user_id": arguments.get("user_id"),
        "media_paths": [str(item) for item in list(arguments.get("media_paths") or [])],
    }


def build_gateway_handlers(
    *,
    gateway: GatewayRuntime,
    directory: GatewayChannelDirectoryStore,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def gateway_status(_: dict[str, Any]) -> dict[str, Any]:
        return _envelope(True, data=gateway.status(), tool_name="agent_gateway_status", level="read_only")

    async def gateway_platforms(arguments: dict[str, Any]) -> dict[str, Any]:
        platform = str(arguments.get("platform") or "").strip()
        data = {"platforms": [gateway.config.platform_status(platform).to_dict()] if platform else gateway.list_platforms()}
        return _envelope(True, data=data, tool_name="agent_gateway_platforms", level="read_only")

    async def gateway_send_message(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_gateway_send_message"
        try:
            action = str(arguments.get("action") or "send").strip().lower()
            if action == "list":
                return _envelope(True, data={"platforms": gateway.list_platforms()}, tool_name=tool, level="read_only")
            if action != "send":
                raise ValueError(f"unsupported gateway message action: {action}")
            params = _gateway_delivery_params(arguments)
            return guards.external(
                tool_name=tool,
                action="gateway.send_message",
                params=params,
                rationale=str(arguments.get("rationale") or "Gateway model tool send requires ActionIntent confirmation."),
                target=str(arguments.get("target") or ""),
                ttl_seconds=arguments.get("ttl_seconds"),
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="external_message", idempotent=False)

    async def gateway_history(arguments: dict[str, Any]) -> dict[str, Any]:
        return _envelope(
            True,
            data={
                "messages": gateway.messages.list(
                    platform=arguments.get("platform"),
                    limit=bounded_int(arguments.get("limit"), default=100, minimum=1, maximum=1000),
                )
            },
            tool_name="agent_gateway_history",
            level="read_only",
        )

    async def gateway_pairing(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_gateway_pairing"
        action = str(arguments.get("action") or "status").strip().lower()
        payload = {
            "action": action,
            "platform": arguments.get("platform"),
            "user_id": arguments.get("user_id"),
            "session_id": arguments.get("session_id"),
            "configured": True,
        }
        if action == "status":
            return _envelope(True, data=payload, tool_name=tool, level="read_only", idempotent=True)
        if action != "create":
            return _envelope(False, error=f"unsupported gateway pairing action: {action}", tool_name=tool, level="stateful", idempotent=False)
        if not control_context_active():
            return guards.stateful(
                tool_name=tool,
                action="gateway.pairing_create",
                params=payload,
                level="stateful",
                target=str(arguments.get("platform") or "gateway_pairing"),
                rationale=str(arguments.get("rationale") or "Gateway pairing changes platform/session routing state and requires ActionIntent confirmation."),
                error="Gateway pairing creation requires ActionIntent confirmation",
                ttl_seconds=arguments.get("ttl_seconds"),
            )
        return _envelope(True, data=payload, tool_name=tool, level="stateful", idempotent=False)

    async def gateway_directory(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_gateway_directory"
        action = str(arguments.get("action") or "list").strip().lower()
        try:
            if action == "list":
                data = {
                    "items": directory.list(
                        platform=arguments.get("platform"),
                        kind=arguments.get("kind"),
                        limit=bounded_int(arguments.get("limit"), default=200, minimum=1, maximum=1000),
                    )
                }
                level = "read_only"
            elif action == "resolve":
                data = {
                    "item": directory.resolve(
                        platform=arguments.get("platform"),
                        name=str(arguments.get("name") or arguments.get("target") or ""),
                        kind=arguments.get("kind"),
                    )
                }
                level = "read_only"
            elif action == "refresh":
                if not control_context_active():
                    return guards.stateful(
                        tool_name=tool,
                        action="gateway.directory_refresh",
                        params=dict(arguments or {}),
                        level="stateful",
                        target="gateway_directory",
                        rationale=str(arguments.get("rationale") or "Refreshing the gateway directory changes platform routing aliases and requires ActionIntent confirmation."),
                        error="Gateway directory refresh requires ActionIntent confirmation",
                        ttl_seconds=arguments.get("ttl_seconds"),
                    )
                data = directory.refresh(config=gateway.config)
                level = "stateful"
            elif action == "upsert":
                params = {
                    "platform": str(arguments.get("platform") or "local"),
                    "name": str(arguments.get("name") or ""),
                    "target": str(arguments.get("target") or ""),
                    "kind": str(arguments.get("kind") or "channel"),
                    "thread_id": arguments.get("thread_id"),
                    "metadata": dict(arguments.get("metadata") or {}),
                }
                if not control_context_active():
                    return guards.stateful(
                        tool_name=tool,
                        action="gateway.directory_upsert",
                        params=params,
                        level="stateful",
                        target=str(arguments.get("name") or arguments.get("target") or "gateway_directory"),
                        rationale=str(arguments.get("rationale") or "Updating the gateway directory changes platform routing aliases and requires ActionIntent confirmation."),
                        error="Gateway directory update requires ActionIntent confirmation",
                        ttl_seconds=arguments.get("ttl_seconds"),
                    )
                data = {
                    "item": directory.upsert(
                        platform=params["platform"],
                        name=params["name"],
                        target=params["target"],
                        kind=params["kind"],
                        thread_id=params.get("thread_id"),
                        metadata=dict(params.get("metadata") or {}),
                    )
                }
                level = "stateful"
            else:
                raise ValueError(f"unsupported gateway directory action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, idempotent=level == "read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    async def gateway_direct_deliver(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_gateway_direct_deliver"
        try:
            params = _gateway_delivery_params(arguments)
            return guards.external(
                tool_name=tool,
                action="gateway.direct_deliver",
                params=params,
                rationale=str(arguments.get("rationale") or "Gateway direct delivery model tool requires ActionIntent confirmation."),
                target=str(arguments.get("target") or ""),
                ttl_seconds=arguments.get("ttl_seconds"),
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="external_message", idempotent=False)

    return {
        "agent_gateway_status": gateway_status,
        "agent_gateway_platforms": gateway_platforms,
        "agent_gateway_send_message": gateway_send_message,
        "agent_gateway_history": gateway_history,
        "agent_gateway_pairing": gateway_pairing,
        "agent_gateway_directory": gateway_directory,
        "agent_gateway_direct_deliver": gateway_direct_deliver,
    }
