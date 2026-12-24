from __future__ import annotations

import json
from typing import Any

from ..control_context import control_context_active
from ..gateway import GatewayRuntime
from ..webhooks import WebhookStore

from .actions import ActionGuards, _envelope
from .gateway import _gateway_delivery_params


def build_messaging_handlers(
    *,
    gateway: GatewayRuntime,
    webhooks: WebhookStore,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def message_send(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_message_send"
        try:
            action = str(arguments.get("action") or "send").strip().lower()
            if action == "list":
                return _envelope(True, data={"platforms": gateway.list_platforms()}, tool_name=tool, level="read_only")
            if action != "send":
                raise ValueError(f"unsupported message action: {action}")
            params = _gateway_delivery_params(arguments, default_platform="")
            return guards.external(
                tool_name=tool,
                action="gateway.send_message",
                params=params,
                rationale=str(arguments.get("rationale") or "Message send model tool requires ActionIntent confirmation."),
                target=str(arguments.get("target") or ""),
                ttl_seconds=arguments.get("ttl_seconds"),
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="external_message", idempotent=False)

    async def webhook(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_webhook"
        action = str(arguments.get("action") or "list").strip().lower()
        try:
            if action == "list":
                data = {"webhooks": webhooks.list()}
                level = "read_only"
            elif action == "subscribe":
                deliver_mode = str(arguments.get("deliver_mode") or "").strip()
                deliver_value = str(arguments.get("deliver") or "desktop_inbox")
                if deliver_mode == "direct_platform":
                    deliver_value = json.dumps(
                        {
                            "mode": "direct_platform",
                            "platform": str(arguments.get("platform") or "local"),
                            "target": str(arguments.get("target") or ""),
                            "thread_id": arguments.get("thread_id"),
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                params = {
                    "name": str(arguments.get("name") or ""),
                    "events": [str(item) for item in list(arguments.get("events") or [])],
                    "prompt": str(arguments.get("prompt") or ""),
                    "deliver": deliver_value,
                    "secret": arguments.get("secret"),
                    "user_id": arguments.get("user_id"),
                    "session_id": arguments.get("session_id"),
                }
                if not control_context_active():
                    return guards.stateful(
                        tool_name=tool,
                        action="webhook.subscribe",
                        params=params,
                        level="stateful",
                        target=str(arguments.get("name") or "webhook"),
                        rationale=str(arguments.get("rationale") or "Webhook subscriptions persist future external triggers and require ActionIntent confirmation."),
                        error="Webhook subscription requires ActionIntent confirmation",
                        ttl_seconds=arguments.get("ttl_seconds"),
                    )
                data = {
                    "webhook": webhooks.subscribe(
                        name=params["name"],
                        events=list(params["events"]),
                        prompt=params["prompt"],
                        deliver=str(params["deliver"] or "desktop_inbox"),
                        secret=params.get("secret"),
                    )
                }
                level = "stateful"
            elif action == "remove":
                if not control_context_active():
                    return guards.stateful(
                        tool_name=tool,
                        action="webhook.remove",
                        params={
                            "webhook_id": str(arguments.get("webhook_id") or ""),
                            "user_id": arguments.get("user_id"),
                            "session_id": arguments.get("session_id"),
                        },
                        level="stateful",
                        target=str(arguments.get("webhook_id") or "webhook"),
                        rationale=str(arguments.get("rationale") or "Webhook removal changes durable trigger configuration and requires ActionIntent confirmation."),
                        error="Webhook removal requires ActionIntent confirmation",
                        ttl_seconds=arguments.get("ttl_seconds"),
                    )
                data = {"deleted": webhooks.remove(str(arguments.get("webhook_id") or ""))}
                level = "stateful"
            elif action == "trigger":
                return guards.stateful(
                    tool_name=tool,
                    action="webhook.trigger",
                    params={
                        "webhook_id": str(arguments.get("webhook_id") or ""),
                        "event": str(arguments.get("event") or "event"),
                        "payload": dict(arguments.get("payload") or {}),
                        "signature": arguments.get("signature"),
                        "session_id": arguments.get("session_id"),
                        "user_id": arguments.get("user_id"),
                    },
                    level="external_message",
                    rationale=str(arguments.get("rationale") or "Webhook trigger model tool requires ActionIntent confirmation."),
                    target=str(arguments.get("webhook_id") or ""),
                    error="Webhook trigger requires ActionIntent confirmation",
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            else:
                raise ValueError(f"unsupported webhook action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, target=action, idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    return {
        "agent_message_send": message_send,
        "agent_webhook": webhook,
    }
