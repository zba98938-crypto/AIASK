"""Intent creation, durable memory, and search tools bound to one session store."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..control_context import control_context_active
from ..intents import ActionIntentStore, public_intent
from ..sessions.memory import FinancialMemoryStore
from ..sessions.store import AgentSessionStore
from ..sessions.utils import redact_audit_text
from .execution import aiask_envelope


@dataclass(frozen=True, slots=True)
class _IntentOrigin:
    description: str
    tool: str
    level: str
    guard: str


_ORIGINS = {
    "file": _IntentOrigin("file mutation", "agent_file_*", "filesystem_write", "filesystem_guard"),
    "browser": _IntentOrigin("browser automation", "agent_browser_*", "browser_state", "browser_guard"),
    "terminal": _IntentOrigin("terminal execution", "agent_terminal", "process_execution", "terminal_guard"),
    "process": _IntentOrigin("process control", "agent_process", "process_control", "process_guard"),
    "code": _IntentOrigin("code execution", "agent_execute_python", "code_execution", "code_execution_guard"),
    "plugin": _IntentOrigin("dynamic plugin execution", "agent_plugin_*", "stateful", "plugin_guard"),
}


def _direct_creation_guard(action: str) -> dict[str, Any] | None:
    category, separator, _ = action.partition(".")
    origin = _ORIGINS.get(category)
    if not separator or origin is None:
        return None
    if category == "plugin" and action not in {"plugin.tool_call", "plugin.command_call"}:
        return None
    return aiask_envelope(
        False,
        data={
            "action": action,
            "reason": f"{origin.description} intents must be created by the matching {origin.tool} tool",
        },
        error=f"{origin.description} intents cannot be created through the generic intent tool",
        tool_name="agent_action_intent_create",
        source_chain=["aiask_agent.intents", f"aiask_agent.{origin.guard}"],
        side_effect={
            "level": origin.level,
            "target": action,
            "confirmation_required": True,
            "idempotent": False,
        },
        error_code=f"{category.upper()}_INTENT_DIRECT_CREATE_BLOCKED",
    )


@dataclass(frozen=True, slots=True)
class SessionHandlers:
    intents: ActionIntentStore
    sessions: AgentSessionStore
    memories: FinancialMemoryStore

    async def action_intent_create(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            action = str(arguments.get("action") or "")
            blocked = _direct_creation_guard(action)
            if blocked is not None:
                return blocked
            params = dict(arguments.get("params") or {})
            if action.startswith(("memory.", "learning.", "rl.", "job.", "gateway.", "webhook.")):
                params.setdefault("_state_path", str(self.sessions.path))
            intent = self.intents.create(
                action=action,
                params=params,
                user_id=arguments.get("user_id"),
                rationale=arguments.get("rationale"),
                ttl_seconds=int(arguments.get("ttl_seconds") or 86400),
            )
            return aiask_envelope(
                True,
                data={"intent": public_intent(intent)},
                error=None,
                tool_name="agent_action_intent_create",
                source_chain=["aiask_agent.intents"],
                side_effect={
                    "level": "stateful",
                    "target": intent.get("intent_id"),
                    "confirmation_required": True,
                    "idempotent": False,
                },
            )
        except Exception as exc:
            return aiask_envelope(
                False,
                data=None,
                error=redact_audit_text(str(exc)),
                tool_name="agent_action_intent_create",
                source_chain=["aiask_agent.intents"],
                error_code="INTENT_CREATE_FAILED",
            )

    async def action_intent_get(self, arguments: dict[str, Any]) -> dict[str, Any]:
        intent_id = str(arguments.get("intent_id") or "").strip()
        intent = self.intents.get(intent_id) if intent_id else None
        if intent is None:
            return aiask_envelope(
                False,
                data=None,
                error=redact_audit_text(f"intent not found: {intent_id}"),
                tool_name="agent_action_intent_get",
                source_chain=["aiask_agent.intents"],
                error_code="NOT_FOUND",
            )
        return aiask_envelope(
            True,
            data={"intent": public_intent(intent)},
            error=None,
            tool_name="agent_action_intent_get",
            source_chain=["aiask_agent.intents"],
        )

    async def memory_save(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if not control_context_active():
                intent = self.intents.create(
                    action="memory.save",
                    params={**dict(arguments or {}), "_state_path": str(self.sessions.path)},
                    user_id=arguments.get("user_id"),
                    rationale=arguments.get("rationale") or "Long-term memory writes require ActionIntent confirmation.",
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
                    },
                    error="memory mutation requires ActionIntent confirmation",
                    tool_name="agent_memory_save",
                    source_chain=["aiask_agent.memory", "aiask_agent.intents"],
                    side_effect={
                        "level": "stateful",
                        "target": arguments.get("symbol") or arguments.get("research_topic") or "memory",
                        "confirmation_required": True,
                        "idempotent": False,
                    },
                    error_code="ACTION_INTENT_REQUIRED",
                )
            item = self.memories.add(
                content=str(arguments.get("content") or ""),
                user_id=arguments.get("user_id"),
                symbol=arguments.get("symbol"),
                strategy_id=arguments.get("strategy_id"),
                research_topic=arguments.get("research_topic"),
            )
            return aiask_envelope(
                True,
                data={"memory": item},
                error=None,
                tool_name="agent_memory_save",
                source_chain=["aiask_agent.memory"],
                side_effect={
                    "level": "stateful",
                    "target": item["memory_id"],
                    "confirmation_required": False,
                    "idempotent": False,
                },
            )
        except Exception as exc:
            return aiask_envelope(
                False,
                data=None,
                error=str(exc),
                tool_name="agent_memory_save",
                source_chain=["aiask_agent.memory"],
                error_code="MEMORY_SAVE_FAILED",
            )

    async def memory_search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return aiask_envelope(
            True,
            data={
                "items": self.memories.search(
                    query=arguments.get("query"),
                    user_id=arguments.get("user_id"),
                    symbol=arguments.get("symbol"),
                    strategy_id=arguments.get("strategy_id"),
                    research_topic=arguments.get("research_topic"),
                    limit=int(arguments.get("limit") or 20),
                )
            },
            error=None,
            tool_name="agent_memory_search",
            source_chain=["aiask_agent.memory"],
        )

    async def memory(self, arguments: dict[str, Any]) -> dict[str, Any]:
        action = str(arguments.get("action") or "search").strip().lower()
        if action == "save":
            return await self.memory_save(arguments)
        if action == "search":
            return await self.memory_search(arguments)
        if action == "status":
            return aiask_envelope(
                True,
                data={"provider": "aiask_builtin", "configured": True},
                error=None,
                tool_name="agent_memory",
                source_chain=["aiask_agent.memory"],
            )
        return aiask_envelope(
            False,
            data=None,
            error=f"unsupported memory action: {action}",
            tool_name="agent_memory",
            source_chain=["aiask_agent.memory"],
            error_code="INVALID_REQUEST",
        )

    async def session_search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return aiask_envelope(
            True,
            data={
                "items": self.sessions.search(
                    query=str(arguments.get("query") or ""),
                    session_id=arguments.get("session_id"),
                    user_id=arguments.get("user_id"),
                    limit=int(arguments.get("limit") or 20),
                )
            },
            error=None,
            tool_name="agent_session_search",
            source_chain=["aiask_agent.session_store"],
        )
