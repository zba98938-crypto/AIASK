from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from fastapi import Request

from ..approvals import ApprovalStore
from ..intents import ActionIntentStore, IntentExecutor
from ..runtime import AgentRuntime
from ..runtime.factories import FullRuntimeManager

from .audit import _audited_runtime_tool_call


@dataclass(frozen=True, slots=True)
class FactoryControl:
    runtime: AgentRuntime
    intent_executor: IntentExecutor
    full_runtime_manager: FullRuntimeManager
    factor_factory_status: Callable[..., Awaitable[dict[str, Any]]]

    @property
    def intent_store(self) -> ActionIntentStore:
        return self.intent_executor.store

    def approval_store(self) -> ApprovalStore:
        return ApprovalStore(self.runtime.session_store.path)

    async def execute_confirmed_action(
        self,
        target_tool: str,
        target_action: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        from ..adapters.confirmed_actions import execute_confirmed_action

        runtime = (
            self.full_runtime_manager.build()
            if str(target_tool or "").strip() in {"browser", "terminal", "process", "code"}
            else None
        )
        result = await execute_confirmed_action(target_tool, target_action, params, runtime=runtime)
        if str(target_tool or "").strip() in {"acp", "mcp", "plugin", "skill", "skill_pack"} and result.get("success") is not False:
            pending = self.runtime.refresh_tool_registry()
            try:
                await self.full_runtime_manager.aclose()
            finally:
                if pending is not None:
                    await pending
        return result

    async def audited_domain_tool_call(
        self,
        tool_name: str,
        payload: dict[str, Any],
        *,
        request: Request,
        source_chain: list[str],
        result_guard: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        tool = self.runtime.tool_registry.get(tool_name)
        metadata = dict(getattr(tool, "metadata", {}) or {}) if tool else {}
        return await _audited_runtime_tool_call(
            self.runtime,
            tool_name,
            dict(payload or {}),
            headers=request.headers,
            metadata=metadata,
            source_chain=source_chain,
            result_guard=result_guard,
        )
