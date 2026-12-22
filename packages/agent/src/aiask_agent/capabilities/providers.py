from __future__ import annotations

from typing import Any

from ..acp import ACPManager
from ..control_context import control_context_active
from ..mcp_client import MCPAggregator, MCPOAuthRequired
from ..models.providers import ModelProviderRegistry
from ..security import SecurityScanner
from ..sessions.memory_providers import MemoryProviderManager
from ..skill_packs import SkillPackManager

from .actions import ActionGuards, _control_context_required_envelope, _envelope


def build_providers_handlers(
    *,
    mcp: MCPAggregator,
    model_registry: ModelProviderRegistry,
    memory_providers: MemoryProviderManager,
    acp: ACPManager,
    security_scanner: SecurityScanner,
    skill_packs: SkillPackManager,
    guards: ActionGuards,
) -> dict[str, Any]:
    async def mcp_manage(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_mcp_manage"
        action = str(arguments.get("action") or "servers").strip().lower()
        try:
            if action == "servers":
                data = {"servers": mcp.servers_summary(include_all=True)}
            elif action == "tools":
                data = {"tools": mcp.tools_summary(include_all=True)}
            elif action in {"resources", "prompts"}:
                summary = mcp.resources_summary(include_all=True) if action == "resources" else mcp.prompts_summary(include_all=True)
                data = {action: summary, "enabled": bool(summary)}
            elif action == "oauth_status":
                data = {"servers": mcp.oauth_status(include_all=True)}
            elif action == "discover":
                data = await mcp.discover(str(arguments.get("server") or ""))
            elif action == "resource_read":
                data = await mcp.read_resource(str(arguments.get("server") or ""), str(arguments.get("uri") or ""))
            elif action == "prompt_get":
                data = await mcp.get_prompt(
                    str(arguments.get("server") or ""),
                    str(arguments.get("prompt") or arguments.get("name") or ""),
                    dict(arguments.get("arguments") or {}),
                )
            elif action == "oauth_start":
                data = mcp.oauth_start(
                    str(arguments.get("server") or ""),
                    redirect_uri=arguments.get("redirect_uri"),
                    scope=arguments.get("scope"),
                )
            elif action == "oauth_callback":
                if not control_context_active():
                    return _control_context_required_envelope(
                        tool_name=tool,
                        action="mcp.oauth_callback",
                        level="stateful",
                        target=str(arguments.get("server") or "mcp_oauth"),
                        reason="MCP OAuth callback can carry credentials and requires a local control-token route.",
                    )
                data = mcp.oauth_callback(str(arguments.get("server") or ""), dict(arguments.get("token") or arguments))
            elif action == "test":
                server_name = str(arguments.get("server") or "")
                data = {"server": server_name, "configured": any(item.get("name") == server_name for item in mcp.servers_summary(include_all=True))}
            else:
                raise ValueError(f"unsupported mcp action: {action}")
            return _envelope(True, data=data, tool_name=tool, level="read_only")
        except MCPOAuthRequired as exc:
            return _envelope(False, data=exc.payload, error="MCP OAuth authorization is required", tool_name=tool, level="stateful")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    async def model_manage(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_model_manage"
        action = str(arguments.get("action") or "status").strip().lower()
        try:
            if action == "status":
                data = model_registry.status()
                level = "read_only"
            elif action == "providers":
                usage = model_registry.usage_store.summary()
                data = {"providers": [item.public(usage) for item in model_registry.providers()]}
                level = "read_only"
            elif action == "credential_pool":
                data = model_registry.credential_pool_status(arguments.get("provider"))
                level = "read_only"
            elif action == "select":
                provider = str(arguments.get("provider") or model_registry.active_provider_name())
                selected = model_registry.select_credential(provider)
                data = {"provider": provider, "credential": selected.public() if selected else None, "selected": bool(selected)}
                level = "read_only"
            elif action == "record_attempt":
                if not control_context_active():
                    return _control_context_required_envelope(
                        tool_name=tool,
                        action="model.record_attempt",
                        level="stateful",
                        target=str(arguments.get("provider") or model_registry.active_provider_name()),
                        reason="Model provider attempt accounting requires an internal runtime control context.",
                    )
                data = model_registry.record_attempt(
                    provider=str(arguments.get("provider") or model_registry.active_provider_name()),
                    credential_id=str(arguments.get("credential_id") or ""),
                    success=bool(arguments.get("success")),
                    error=arguments.get("error"),
                )
                level = "stateful"
            elif action == "classify_error":
                data = {"error_class": model_registry.classify_error(arguments.get("error"))}
                level = "read_only"
            elif action == "prompt_cache":
                data = model_registry.status().get("prompt_cache") or {}
                level = "read_only"
            else:
                raise ValueError(f"unsupported model action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, target=action, idempotent=level == "read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    async def memory_manage(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_memory_manage"
        action = str(arguments.get("action") or "status").strip().lower()
        try:
            if action == "status":
                data = memory_providers.status()
                level = "read_only"
            elif action == "catalog":
                data = memory_providers.catalog()
                level = "read_only"
            elif action == "save":
                if not control_context_active():
                    return guards.stateful(
                        tool_name=tool,
                        action="memory.save",
                        params=dict(arguments or {}),
                        level="stateful",
                        target=str(arguments.get("symbol") or arguments.get("research_topic") or "memory"),
                        rationale=str(arguments.get("rationale") or "Long-term memory writes require ActionIntent confirmation."),
                        error="memory mutation requires ActionIntent confirmation",
                        ttl_seconds=arguments.get("ttl_seconds"),
                    )
                data = {"memory": memory_providers.save(arguments)}
                level = "stateful"
            elif action == "search":
                data = {"memories": memory_providers.search(arguments)}
                level = "read_only"
            elif action == "audit":
                data = memory_providers.audit()
                level = "read_only"
            else:
                raise ValueError(f"unsupported memory action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, target=action, idempotent=level == "read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    async def acp_manage(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_acp_manage"
        action = str(arguments.get("action") or "status").strip().lower()
        try:
            if action in {"register_mcp_server", "remove_mcp_server"} and not control_context_active():
                return guards.capability(
                    tool_name=tool,
                    action=f"acp.{action}",
                    params=dict(arguments or {}),
                    level="stateful",
                    target=str(arguments.get("name") or action),
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            if action == "status":
                data = acp.status()
                level = "read_only"
            elif action == "readiness":
                data = acp.readiness()
                level = "read_only"
            elif action == "register_mcp_server":
                data = acp.register_server(arguments)
                level = "stateful"
            elif action == "remove_mcp_server":
                data = acp.remove_server(str(arguments.get("name") or ""))
                level = "stateful"
            else:
                raise ValueError(f"unsupported ACP action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, target=str(arguments.get("name") or action), idempotent=level == "read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    async def security_scan(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_security_scan"
        try:
            return _envelope(
                True,
                data=security_scanner.scan(arguments),
                tool_name=tool,
                level="read_only",
                target=str(arguments.get("path") or arguments.get("url") or "inline"),
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def skill_pack_manage(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_skill_pack_manage"
        action = str(arguments.get("action") or "list").strip().lower()
        try:
            if action == "install" and not control_context_active():
                return guards.capability(
                    tool_name=tool,
                    action="skill_pack.install",
                    params=dict(arguments or {}),
                    level="filesystem_write",
                    target=str(arguments.get("pack") or arguments.get("name") or "skill_pack"),
                    ttl_seconds=arguments.get("ttl_seconds"),
                )
            if action == "list":
                data = {"packs": skill_packs.list()}
                level = "read_only"
            elif action == "status":
                data = skill_packs.status()
                level = "read_only"
            elif action == "install":
                pack = str(arguments.get("pack") or arguments.get("name") or "")
                data = skill_packs.install(pack, overwrite=bool(arguments.get("overwrite")))
                level = "filesystem_write"
            elif action == "audit":
                data = skill_packs.audit()
                level = "read_only"
            else:
                raise ValueError(f"unsupported skill pack action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, target=str(arguments.get("pack") or action), idempotent=level == "read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="filesystem_write", idempotent=False)

    return {
        "agent_mcp_manage": mcp_manage,
        "agent_model_manage": model_manage,
        "agent_memory_manage": memory_manage,
        "agent_acp_manage": acp_manage,
        "agent_security_scan": security_scan,
        "agent_skill_pack_manage": skill_pack_manage,
    }
