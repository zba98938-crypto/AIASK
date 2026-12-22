from __future__ import annotations

from ..adapters.confirmed_actions import factor_factory_status
from ..env_config import load_project_env
from ..intents import ActionIntentStore, IntentExecutor
from ..runtime import AgentRuntime
from ..runtime.factories import FullRuntimeManager, build_runtime_and_executor as _build_runtime_and_executor

from .factory import FactoryControl


def build_app_resources(
    runtime: AgentRuntime | None,
    intent_executor: IntentExecutor | None,
) -> FactoryControl:
    """Bind the same confirmed-action and runtime ownership rules for both HTTP servers."""
    load_project_env()
    if runtime is None:
        runtime, default_executor = _build_runtime_and_executor()
        intent_executor = intent_executor or default_executor
    if intent_executor is None:
        intent_executor = IntentExecutor(ActionIntentStore())
    factory = FactoryControl(
        runtime=runtime,
        intent_executor=intent_executor,
        full_runtime_manager=FullRuntimeManager(runtime, intent_executor.store),
        factor_factory_status=factor_factory_status,
    )
    intent_executor.set_confirmed_action_executor(factory.execute_confirmed_action)
    return factory
