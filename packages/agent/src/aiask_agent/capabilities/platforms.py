from __future__ import annotations

from typing import Any

from ..numeric import bounded_int
from ..platform_apis import DiscordServerClient, FeishuClient

from .actions import ActionGuards, _envelope


def build_platforms_handlers(
    *,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def feishu_doc_read(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            data = FeishuClient(domain=str(arguments.get("domain") or "feishu")).read_doc(
                document_id=arguments.get("document_id"),
                url=arguments.get("url"),
            )
            success = bool(data.get("configured")) and not data.get("error")
            return _envelope(success, data=data, error=None if success else str(data.get("error") or "Feishu credentials are not configured"), tool_name="agent_feishu_doc_read")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_feishu_doc_read")

    async def feishu_comments(arguments: dict[str, Any], *, tool_name: str) -> dict[str, Any]:
        try:
            client = FeishuClient(domain=str(arguments.get("domain") or "feishu"))
            if tool_name == "agent_feishu_drive_list_comments":
                data = client.list_comments(
                    file_token=str(arguments.get("file_token") or ""),
                    file_type=str(arguments.get("file_type") or "docx"),
                    page_token=arguments.get("page_token"),
                    page_size=bounded_int(arguments.get("page_size"), default=50, minimum=1, maximum=100),
                )
                level = "read_only"
            elif tool_name == "agent_feishu_drive_list_comment_replies":
                data = client.list_comment_replies(
                    file_token=str(arguments.get("file_token") or ""),
                    comment_id=str(arguments.get("comment_id") or ""),
                    file_type=str(arguments.get("file_type") or "docx"),
                    page_token=arguments.get("page_token"),
                    page_size=bounded_int(arguments.get("page_size"), default=100, minimum=1, maximum=100),
                )
                level = "read_only"
            elif tool_name == "agent_feishu_drive_reply_comment":
                return guards.external(
                    tool_name=tool_name,
                    action="feishu_drive.reply_comment",
                    params={
                        "domain": str(arguments.get("domain") or "feishu"),
                        "file_token": str(arguments.get("file_token") or ""),
                        "comment_id": str(arguments.get("comment_id") or ""),
                        "message": str(arguments.get("message") or ""),
                        "user_id": arguments.get("user_id"),
                    },
                    rationale=str(arguments.get("rationale") or "Feishu drive comment reply requires ActionIntent confirmation."),
                    target=str(arguments.get("file_token") or ""),
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            else:
                return guards.external(
                    tool_name=tool_name,
                    action="feishu_drive.add_comment",
                    params={
                        "domain": str(arguments.get("domain") or "feishu"),
                        "file_token": str(arguments.get("file_token") or ""),
                        "message": str(arguments.get("message") or ""),
                        "user_id": arguments.get("user_id"),
                    },
                    rationale=str(arguments.get("rationale") or "Feishu drive comment creation requires ActionIntent confirmation."),
                    target=str(arguments.get("file_token") or ""),
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            response = dict(data.get("response") or {})
            success = bool(data.get("configured")) and (not response or bool(response.get("ok")))
            return _envelope(success, data=data, error=None if success else str(response.get("error") or "Feishu API call failed"), tool_name=tool_name, level=level, idempotent=level == "read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool_name, level="external_message", idempotent=False)

    async def discord_channel_send(arguments: dict[str, Any]) -> dict[str, Any]:
        return guards.external(
            tool_name="agent_discord_channel_send",
            action="discord.channel_send",
            params={
                "channel_id": str(arguments.get("channel_id") or ""),
                "message": str(arguments.get("message") or ""),
                "thread_id": arguments.get("thread_id"),
                "session_id": arguments.get("session_id"),
                "user_id": arguments.get("user_id"),
            },
            rationale=str(arguments.get("rationale") or "Discord channel send requires ActionIntent confirmation."),
            target=str(arguments.get("channel_id") or ""),
            ttl_seconds=arguments.get("ttl_seconds"),
        )

    async def discord_server(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_discord_server"
        action = str(arguments.get("action") or "").strip()
        admin_actions = {"pin_message", "unpin_message", "create_thread", "add_role", "remove_role"}
        try:
            if action in admin_actions:
                return guards.require(
                    tool_name=tool,
                    action=f"discord.{action}",
                    params={
                        "guild_id": str(arguments.get("guild_id") or ""),
                        "channel_id": str(arguments.get("channel_id") or ""),
                        "discord_user_id": str(arguments.get("user_id") or ""),
                        "role_id": str(arguments.get("role_id") or ""),
                        "message_id": str(arguments.get("message_id") or ""),
                        "name": str(arguments.get("name") or ""),
                        "auto_archive_duration": bounded_int(arguments.get("auto_archive_duration"), default=1440, minimum=60, maximum=10080),
                        "rationale": str(arguments.get("rationale") or "Discord server management actions can change channel or member state."),
                    },
                    rationale=str(arguments.get("rationale") or "Discord server management actions can change channel or member state."),
                    error="Discord server management requires ActionIntent confirmation",
                    level="platform_admin",
                    target=str(arguments.get("channel_id") or arguments.get("guild_id") or action),
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            data = DiscordServerClient().call(
                action=action,
                guild_id=str(arguments.get("guild_id") or ""),
                channel_id=str(arguments.get("channel_id") or ""),
                user_id=str(arguments.get("user_id") or ""),
                role_id=str(arguments.get("role_id") or ""),
                message_id=str(arguments.get("message_id") or ""),
                query=str(arguments.get("query") or ""),
                name=str(arguments.get("name") or ""),
                limit=bounded_int(arguments.get("limit"), default=50, minimum=1, maximum=100),
                before=str(arguments.get("before") or ""),
                after=str(arguments.get("after") or ""),
                auto_archive_duration=bounded_int(arguments.get("auto_archive_duration"), default=1440, minimum=60, maximum=10080),
            )
            success = bool(data.get("configured")) and data.get("ok") is not False
            level = "platform_admin" if action in admin_actions else "read_only"
            return _envelope(success, data=data, error=None if success else str(data.get("error") or "Discord API call failed"), tool_name=tool, level=level, idempotent=action not in admin_actions)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="platform_admin", idempotent=False)

    return {
        "agent_feishu_doc_read": feishu_doc_read,
        "agent_feishu_drive_list_comments": lambda arguments: feishu_comments(arguments, tool_name="agent_feishu_drive_list_comments"),
        "agent_feishu_drive_list_comment_replies": lambda arguments: feishu_comments(arguments, tool_name="agent_feishu_drive_list_comment_replies"),
        "agent_feishu_drive_reply_comment": lambda arguments: feishu_comments(arguments, tool_name="agent_feishu_drive_reply_comment"),
        "agent_feishu_drive_add_comment": lambda arguments: feishu_comments(arguments, tool_name="agent_feishu_drive_add_comment"),
        "agent_discord_channel_send": discord_channel_send,
        "agent_discord_server": discord_server,
    }
