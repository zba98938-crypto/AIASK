from __future__ import annotations

from ..intents import ActionIntentStore, IntentExecutor
from .cleanup import PendingCleanup
from .loop import AgentRuntime
from ..sessions.store import AgentSessionStore
from ..tool_registry import build_default_tool_registry
from ..tools.policy import GENERAL_FULL_TOOLSET, ToolPolicy, ToolPolicyEngine


def build_runtime_and_executor() -> tuple[AgentRuntime, IntentExecutor]:
    session_store = AgentSessionStore()
    intent_store = ActionIntentStore()
    registry = build_default_tool_registry(intent_store, session_store=session_store)
    return AgentRuntime(session_store=session_store, tool_registry=registry), IntentExecutor(intent_store)


class FullRuntimeManager:
    """Full mode borrows the base runtime’s model, session store and cron owner."""

    def __init__(self, runtime: AgentRuntime, intent_store: ActionIntentStore | None = None) -> None:
        self._runtime = runtime
        self._intent_store = intent_store
        self._full_runtime: AgentRuntime | None = None
        self._retired = PendingCleanup()

    def current(self) -> AgentRuntime | None:
        return self._full_runtime

    def active(self) -> bool:
        return self._full_runtime is not None

    def build(self) -> AgentRuntime:
        if self._full_runtime is not None:
            if self._full_runtime.model_client is self._runtime.model_client:
                return self._full_runtime
            # A settings update replaced and closed the previous model client.
            self.reset()
        policy = ToolPolicy(
            toolset=GENERAL_FULL_TOOLSET,
            general_tools_enabled=True,
            workspace_roots=self._runtime.tool_registry.policy_engine.policy.workspace_roots,
        )
        self._full_runtime = AgentRuntime(
            owns_resources=False,
            model_client=self._runtime.model_client,
            session_store=self._runtime.session_store,
            tool_registry=build_default_tool_registry(
                self._intent_store,
                session_store=self._runtime.session_store,
                policy_engine=ToolPolicyEngine(policy),
            ),
            model=self._runtime.model,
            max_iterations=self._runtime.max_iterations,
            model_timeout_seconds=self._runtime.model_timeout_seconds,
            tool_timeout_seconds=self._runtime.tool_timeout_seconds,
            retry_attempts=self._runtime.retry_attempts,
        )
        return self._full_runtime

    def reset(self) -> None:
        self.close()

    def close(self) -> None:
        full, self._full_runtime = self._full_runtime, None
        if full is not None:
            pending = full.close()
            if pending is not None:
                self._retired.track(pending)

    async def aclose(self) -> None:
        full, self._full_runtime = self._full_runtime, None
        try:
            if full is not None:
                await full.aclose()
        finally:
            await self._retired.drain()
