from __future__ import annotations

from typing import Any

from ..acp import ACPManager
from ..gateway import GatewayChannelDirectoryStore, GatewayConfigStore, GatewayMessageStore, GatewayRuntime
from ..intents import ActionIntentStore
from ..learning_loop import LearningLoop
from ..mcp_client import MCPAggregator
from ..models.providers import ModelProviderRegistry, ProviderUsageStore
from ..plugin_runtime import NativePluginManager
from ..rl_atropos import RLAtroposManager
from ..security import SecurityScanner
from ..sessions.memory_providers import MemoryProviderManager
from ..sessions.store import AgentSessionStore
from ..sessions.todo import FinancialTodoStore
from ..skill_packs import SkillPackManager
from ..tools.policy import ToolPolicy
from ..webhooks import WebhookStore

from .actions import ActionGuards, _envelope
from .gateway import build_gateway_handlers
from .handoff import build_handoff_handlers
from .homeassistant import build_homeassistant_handlers
from .learning import build_learning_handlers
from .media_handlers import build_media_handlers
from .message_outbox import MessageOutbox
from .messaging import build_messaging_handlers
from .planning_handlers import build_planning_handlers
from .platforms import build_platforms_handlers
from .plugins import build_plugins_handlers
from .providers import build_providers_handlers
from .skill_store import SkillStore
from .skills import build_skills_handlers
from .terminal_status import build_terminal_status_handlers
from .training import build_training_handlers
from .web_handlers import build_web_handlers


def build_native_capability_handlers(
    *,
    policy: ToolPolicy,
    session_store: AgentSessionStore,
    intent_store: ActionIntentStore | None = None,
    todo_store: FinancialTodoStore | None = None,
    skill_store: SkillStore | None = None,
    plugin_store: NativePluginManager | None = None,
    outbox: MessageOutbox | None = None,
) -> dict[str, Any]:
    """Build full-mode tools. The legacy outbox parameter is accepted for compatibility.

    Message tools create intents for confirmed gateway delivery. They never send
    directly through an outbox during a model call.
    """
    intents = intent_store or ActionIntentStore()
    guards = ActionGuards(intents, session_store.path)
    todos = todo_store or FinancialTodoStore(session_store.path)
    skills = skill_store or SkillStore()
    plugins = plugin_store or NativePluginManager()
    mcp = MCPAggregator()
    model_registry = ModelProviderRegistry(usage_store=ProviderUsageStore(session_store.path))
    memory_providers = MemoryProviderManager(path=session_store.path)
    acp = ACPManager(mcp=mcp)
    security_scanner = SecurityScanner(policy=policy)
    skill_packs = SkillPackManager(skill_store=skills)
    webhooks = WebhookStore(session_store.path)
    directory = GatewayChannelDirectoryStore(session_store.path)
    gateway = GatewayRuntime(
        config=GatewayConfigStore(),
        messages=GatewayMessageStore(session_store.path),
        directory=directory,
    )
    rl = RLAtroposManager(session_store.path)
    learning = LearningLoop(session_store=session_store, state_path=session_store.path)
    web_handlers = build_web_handlers(_envelope)
    media_handlers = build_media_handlers(_envelope)
    planning_handlers = build_planning_handlers(_envelope, todos=todos, session_store=session_store)

    return {
        **web_handlers,
        **planning_handlers,
        **build_skills_handlers(skills=skills, guards=guards),
        **build_plugins_handlers(plugins=plugins, guards=guards),
        **build_providers_handlers(
            mcp=mcp,
            model_registry=model_registry,
            memory_providers=memory_providers,
            acp=acp,
            security_scanner=security_scanner,
            skill_packs=skill_packs,
            guards=guards,
        ),
        **build_terminal_status_handlers(session_store=session_store),
        **build_gateway_handlers(gateway=gateway, directory=directory, guards=guards),
        **build_handoff_handlers(session_store=session_store),
        **build_learning_handlers(learning=learning, guards=guards),
        **build_homeassistant_handlers(guards=guards),
        **build_platforms_handlers(guards=guards),
        **build_training_handlers(rl=rl, guards=guards),
        **media_handlers,
        **build_messaging_handlers(gateway=gateway, webhooks=webhooks, guards=guards),
    }
