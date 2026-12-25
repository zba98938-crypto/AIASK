"""Gateway messages, webhooks and connected platform actions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...numeric import bounded_int
from .common import _execution_failed


async def _execute_gateway(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        from ...gateway import (
            DeliveryRouter,
            GatewayChannelDirectoryStore,
            GatewayConfigStore,
            GatewayMessageStore,
            adapter_for,
            normalize_platform,
        )
        from ...paths import default_state_db_path

        payload = dict(params or {})
        state_path = Path(str(payload.get("_state_path") or default_state_db_path()))
        directory = GatewayChannelDirectoryStore(state_path)
        router = DeliveryRouter(
            messages=GatewayMessageStore(state_path),
            directory=directory,
        )
        if action == "retry":
            message_id = str(payload.get("message_id") or "").strip()
            if not message_id:
                raise ValueError("message_id is required for gateway retry")
            data = await router.retry(message_id)
            return {"success": True, "data": data, "error": None}
        if action == "pairing_create":
            data = {
                "action": "create",
                "platform": payload.get("platform"),
                "user_id": payload.get("user_id"),
                "session_id": payload.get("session_id"),
                "configured": True,
            }
            return {"success": True, "data": data, "error": None}
        if action == "directory_refresh":
            data = directory.refresh(config=GatewayConfigStore())
            return {"success": True, "data": data, "error": None}
        if action == "directory_upsert":
            data = {
                "item": directory.upsert(
                    platform=str(payload.get("platform") or "local"),
                    name=str(payload.get("name") or ""),
                    target=str(payload.get("target") or ""),
                    kind=str(payload.get("kind") or "channel"),
                    thread_id=payload.get("thread_id"),
                    metadata=dict(payload.get("metadata") or {}),
                )
            }
            return {"success": True, "data": data, "error": None}
        if action in {"platform_start", "platform_stop"}:
            platform = normalize_platform(str(payload.get("platform") or ""))
            if not platform:
                raise ValueError("platform is required for gateway platform control")
            status = GatewayConfigStore().platform_status(platform)
            adapter = adapter_for(status)
            data = await (adapter.start() if action == "platform_start" else adapter.stop())
            return {"success": True, "data": data, "error": None}
        if action not in {"send_message", "direct_deliver"}:
            raise ValueError(f"unsupported gateway action: {action}")
        data = await router.send(
            platform=str(payload.get("platform") or "local"),
            target=str(payload.get("target") or ""),
            message=str(payload.get("message") or ""),
            thread_id=payload.get("thread_id"),
            session_id=payload.get("session_id"),
            user_id=payload.get("user_id"),
            media_paths=[str(item) for item in list(payload.get("media_paths") or [])],
        )
        if action == "direct_deliver":
            data["deliver_mode"] = "direct_platform"
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="gateway")


async def _execute_webhook(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        from ...gateway import DeliveryRouter, GatewayChannelDirectoryStore, GatewayMessageStore
        from ...paths import default_state_db_path
        from ...webhooks import WebhookStore

        payload = dict(params or {})
        state_path = Path(str(payload.get("_state_path") or default_state_db_path()))
        webhooks = WebhookStore(state_path)
        if action == "subscribe":
            data = {
                "webhook": webhooks.subscribe(
                    name=str(payload.get("name") or ""),
                    events=[str(item) for item in list(payload.get("events") or [])],
                    prompt=str(payload.get("prompt") or ""),
                    deliver=str(payload.get("deliver") or "desktop_inbox"),
                    secret=payload.get("secret"),
                )
            }
            return {"success": True, "data": data, "error": None}
        if action == "remove":
            data = {"deleted": webhooks.remove(str(payload.get("webhook_id") or ""))}
            return {"success": True, "data": data, "error": None}
        if action != "trigger":
            raise ValueError(f"unsupported webhook action: {action}")
        data = webhooks.render_trigger(
            str(payload.get("webhook_id") or ""),
            event=str(payload.get("event") or "event"),
            payload=dict(payload.get("payload") or {}),
            signature=payload.get("signature"),
        )
        deliver_config = data.get("deliver") if isinstance(data.get("deliver"), dict) else {}
        if isinstance(deliver_config, dict) and deliver_config.get("mode") == "direct_platform":
            routed = await DeliveryRouter(
                messages=GatewayMessageStore(state_path),
                directory=GatewayChannelDirectoryStore(state_path),
            ).send(
                platform=str(deliver_config.get("platform") or "local"),
                target=str(deliver_config.get("target") or ""),
                thread_id=deliver_config.get("thread_id"),
                message=str(data.get("prompt") or ""),
            )
            data["direct_delivery"] = routed
        return {"success": True, "data": data, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="webhook")


async def _execute_feishu_drive(action: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        from ...platform_apis import FeishuClient

        payload = dict(params or {})
        client = FeishuClient(domain=str(payload.get("domain") or "feishu"))
        if action == "reply_comment":
            data = client.reply_comment(
                file_token=str(payload.get("file_token") or ""),
                comment_id=str(payload.get("comment_id") or ""),
                message=str(payload.get("message") or ""),
            )
        elif action == "add_comment":
            data = client.add_comment(
                file_token=str(payload.get("file_token") or ""),
                message=str(payload.get("message") or ""),
            )
        else:
            raise ValueError(f"unsupported Feishu drive action: {action}")
        response = dict(data.get("response") or {})
        success = bool(data.get("configured")) and (not response or bool(response.get("ok")))
        return {
            "success": success,
            "data": data,
            "error": None if success else str(response.get("error") or "Feishu API call failed or is unconfigured"),
        }
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="feishu_drive")


async def _execute_discord(action: str, params: dict[str, Any]) -> dict[str, Any]:
    payload = dict(params or {})
    if action == "channel_send":
        return await _execute_gateway(
            "send_message",
            {
                "platform": "discord",
                "target": str(payload.get("channel_id") or ""),
                "message": str(payload.get("message") or ""),
                "thread_id": payload.get("thread_id"),
                "session_id": payload.get("session_id"),
                "user_id": payload.get("user_id"),
            },
        )
    if action not in {"pin_message", "unpin_message", "create_thread", "add_role", "remove_role"}:
        return _execution_failed(ValueError(f"unsupported Discord action: {action}"), action=action, dependency="discord")
    try:
        from ...platform_apis import DiscordServerClient

        data = DiscordServerClient().call(
            action=action,
            guild_id=str(payload.get("guild_id") or ""),
            channel_id=str(payload.get("channel_id") or ""),
            user_id=str(payload.get("discord_user_id") or payload.get("user_id") or ""),
            role_id=str(payload.get("role_id") or ""),
            message_id=str(payload.get("message_id") or ""),
            name=str(payload.get("name") or ""),
            auto_archive_duration=bounded_int(payload.get("auto_archive_duration"), default=1440, minimum=60, maximum=10080),
        )
        success = bool(data.get("configured")) and data.get("ok") is not False
        return {
            "success": success,
            "data": data,
            "error": None if success else str(data.get("error") or "Discord API call failed or is unconfigured"),
        }
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="discord")


async def _execute_homeassistant(action: str, params: dict[str, Any]) -> dict[str, Any]:
    if action != "call_service":
        return _execution_failed(ValueError(f"unsupported Home Assistant action: {action}"), action=action, dependency="homeassistant")
    try:
        from ... import homeassistant as ha_native

        payload = dict(params or {})
        data = ha_native.call_service(
            domain=str(payload.get("domain") or ""),
            service=str(payload.get("service") or ""),
            entity_id=payload.get("entity_id"),
            data=dict(payload.get("data") or {}),
            confirmed=True,
        )
        success = bool(data.get("configured"))
        return {
            "success": success,
            "data": data,
            "error": None if success else "Home Assistant is not configured or service call failed",
        }
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="homeassistant")
