"""Bind a separate policy-aware handler for each financial MCP and native plugin tool."""

from __future__ import annotations

from typing import Any

from ..intents import ActionIntentStore, public_intent
from ..mcp_client import MCPAggregator, MCPOAuthRequired
from ..plugin_runtime import NativePluginManager
from ..tool_risk import mcp_call_side_effect, strategy_action_params
from .execution import ToolHandler, aiask_envelope, ensure_aiask_envelope


def plugin_side_effect_descriptor(
    side_effect: Any,
    *,
    tool_name: str,
    plugin: str,
    kind: str,
) -> dict[str, Any]:
    if isinstance(side_effect, dict):
        payload = dict(side_effect)
        level = str(payload.get("level") or payload.get("side_effect") or "stateful").strip() or "stateful"
    else:
        level = str(side_effect or "stateful").strip() or "stateful"
        payload = {}
    payload["level"] = level
    payload.setdefault("target", f"{plugin}.{kind}.{tool_name}")
    if level == "read_only" and not bool(payload.get("confirmation_required")):
        payload.setdefault("confirmation_required", False)
        payload.setdefault("idempotent", True)
    else:
        payload["confirmation_required"] = True
        payload.setdefault("idempotent", False)
    return payload


def bind_mcp_handler(
    mcp: MCPAggregator,
    *,
    tool_name: str,
    raw_name: str,
    raw_side_effect: Any,
) -> ToolHandler:
    async def mcp_handler(arguments: dict[str, Any]) -> dict[str, Any]:
        side_effect = mcp_call_side_effect(raw_name, arguments, raw_side_effect=raw_side_effect)
        if side_effect.get("level") != "read_only":
            action = str(side_effect.get("target") or raw_name).replace("strategy_manager.", "")
            if raw_name != "strategy_manager":
                return aiask_envelope(
                    False,
                    data={
                        "tool": raw_name,
                        "side_effect": side_effect,
                        "reason": "Stateful financial MCP tools require an AIASK-native confirmation adapter before direct execution.",
                    },
                    error="Stateful MCP tool calls are blocked by default",
                    tool_name=tool_name,
                    source_chain=["aiask_agent.mcp_client", "aiask_agent.tool_risk"],
                    side_effect=side_effect,
                    error_code="MCP_STATEFUL_ACTION_BLOCKED",
                )
            return aiask_envelope(
                False,
                data={
                    "required_tool": "agent_action_intent_create",
                    "action": f"strategy_manager.{action}",
                    "params": strategy_action_params(arguments),
                    "reason": "Stateful financial MCP actions require a durable confirmation intent.",
                },
                error="MCP action requires durable intent confirmation",
                tool_name=tool_name,
                source_chain=["aiask_agent.mcp_client", "aiask_agent.tool_risk"],
                side_effect=side_effect,
                error_code="ACTION_INTENT_REQUIRED",
            )
        try:
            data = await mcp.call(tool_name, arguments)
            if isinstance(data, dict) and {"success", "data", "error"}.issubset(data):
                return ensure_aiask_envelope(
                    data,
                    tool_name=tool_name,
                    source_chain=["aiask_agent.mcp_client"],
                )
            return aiask_envelope(
                True,
                data=data,
                error=None,
                tool_name=tool_name,
                source_chain=["aiask_agent.mcp_client"],
            )
        except MCPOAuthRequired as exc:
            return aiask_envelope(
                False,
                data=exc.payload,
                error="MCP OAuth authorization is required",
                tool_name=tool_name,
                source_chain=["aiask_agent.mcp_client"],
                error_code="MCP_OAUTH_REQUIRED",
            )
        except Exception as exc:
            return aiask_envelope(
                False,
                data=None,
                error=str(exc),
                tool_name=tool_name,
                source_chain=["aiask_agent.mcp_client"],
                error_code="MCP_CALL_FAILED",
            )

    return mcp_handler


def bind_plugin_handler(
    plugin_manager: NativePluginManager,
    intents: ActionIntentStore,
    *,
    tool_name: str,
    plugin: str,
    raw_name: str,
    kind: str,
    side_effect: dict[str, Any],
) -> ToolHandler:
    async def plugin_handler(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if side_effect.get("level") != "read_only" or bool(side_effect.get("confirmation_required")):
                action = "plugin.command_call" if kind == "command" else "plugin.tool_call"
                intent = intents.create(
                    action=action,
                    params={
                        "plugin": plugin,
                        "tool": raw_name,
                        "kind": kind,
                        "wrapped_name": tool_name,
                        "arguments": dict(arguments or {}),
                        "_created_by_agent_plugin_tool": tool_name,
                    },
                    user_id=arguments.get("user_id"),
                    rationale=arguments.get("rationale")
                    or f"{tool_name} requires ActionIntent confirmation before plugin runner execution.",
                    ttl_seconds=int(arguments.get("ttl_seconds") or 86400),
                )
                intent_id = str(intent.get("intent_id") or "")
                return aiask_envelope(
                    False,
                    data={
                        "required_tool": "agent_action_intent_get",
                        "required_confirmation_endpoint": f"/intents/{intent_id}/confirm",
                        "intent": public_intent(intent),
                        "action_intent_required": True,
                        "executed": False,
                        "plugin": plugin,
                        "tool": raw_name,
                        "kind": kind,
                    },
                    error="plugin runner execution requires ActionIntent confirmation",
                    tool_name=tool_name,
                    source_chain=["aiask_agent.plugin_runtime", "aiask_agent.intents"],
                    side_effect=side_effect,
                    error_code="ACTION_INTENT_REQUIRED",
                )
            data = await plugin_manager.call_tool(tool_name, arguments)
            return aiask_envelope(
                True,
                data=data,
                error=None,
                tool_name=tool_name,
                source_chain=["aiask_agent.plugin_runtime"],
                side_effect=side_effect,
            )
        except Exception as exc:
            return aiask_envelope(
                False,
                data=None,
                error=str(exc),
                tool_name=tool_name,
                source_chain=["aiask_agent.plugin_runtime"],
                error_code="PLUGIN_TOOL_FAILED",
            )

    return plugin_handler
