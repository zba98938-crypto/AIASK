"""Policy-checked tool registration, lookup and per-runtime resource ownership."""

from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

from .adapters import akshare as akshare_adapter
from .adapters import factory_control as factory_control_adapter
from .adapters import quant as quant_adapter
from .adapters import stock_radar as stock_radar_adapter
from .adapters import strategy_factory as strategy_factory_adapter
from .capabilities.native import build_native_capability_handlers
from .code_graph import build_code_graph_query_handler
from .general_tools import build_general_tool_handlers
from .intents import ActionIntentStore
from .mcp_client import MCPAggregator
from .plugin_runtime import NativePluginManager
from .quant_research import QuantResearchStore
from .scheduler import AgentJobStore
from .sessions.memory import FinancialMemoryStore
from .sessions.store import AgentSessionStore
from .tool_risk import mcp_tool_is_live_broker_trade_risk, mcp_tool_metadata
from .tools.catalog import FINANCE_SAFE_TOOL_CATALOG, registration_metadata, tool_descriptions
from .tools.catalog import GENERAL_TOOL_CATALOG as GENERAL_TOOL_CATALOG
from .tools.catalog import SAFE_TOOL_CATALOG as SAFE_TOOL_CATALOG
from .tools.contracts import enrich_tool_contract
from .tools.execution import ToolHandler, aiask_envelope, execute_tool
from .tools.execution import ensure_aiask_envelope as ensure_aiask_envelope
from .tools.external_handlers import bind_mcp_handler, bind_plugin_handler, plugin_side_effect_descriptor
from .tools.job_handlers import JobHandlers
from .tools.policy import (
    GENERAL_FULL_TOOLSET,
    ToolPolicyEngine,
    assert_safe_catalog_names,
    build_policy_from_env,
    ensure_agent_tool_name,
)
from .tools.schemas import TOOL_SCHEMAS
from .tools.session_handlers import SessionHandlers


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    metadata: dict[str, Any] | None = None

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class AgentToolRegistry:
    def __init__(self, *, policy_engine: ToolPolicyEngine | None = None) -> None:
        self._tools: dict[str, AgentTool] = {}
        self.policy_engine = policy_engine or ToolPolicyEngine()
        self.catalog: list[dict[str, Any]] = []
        self.intent_store: ActionIntentStore | None = None
        self._resources = AsyncExitStack()

    async def aclose(self) -> None:
        """Release resources owned by this registry, independent of shared model/session ownership."""
        await self._resources.aclose()

    def register(
        self,
        name: str,
        *,
        description: str,
        parameters: dict[str, Any] | None = None,
        handler: ToolHandler,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        normalized_name = ensure_agent_tool_name(name)
        contract_metadata = enrich_tool_contract({"name": normalized_name, "description": description, **dict(metadata or {})})
        self.policy_engine.require_allowed(normalized_name, contract_metadata)
        self._tools[normalized_name] = AgentTool(
            name=normalized_name,
            description=description,
            parameters=parameters or {"type": "object", "properties": {}, "additionalProperties": True},
            handler=handler,
            metadata=contract_metadata,
        )
        catalog_item = {
            "name": normalized_name,
            "description": description,
            **contract_metadata,
        }
        self.catalog = [item for item in self.catalog if item.get("name") != normalized_name]
        self.catalog.append(catalog_item)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def openai_tools(self) -> list[dict[str, Any]]:
        return [self._tools[name].openai_schema() for name in self.names()]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        tool = self.get(name)
        if tool is None:
            return aiask_envelope(
                False,
                data=None,
                error=f"tool is not registered: {name}",
                tool_name=name,
                source_chain=["aiask_agent.tool_registry"],
                error_code="TOOL_NOT_FOUND",
            )
        return await execute_tool(tool.handler, name, arguments, policy_engine=self.policy_engine)


@dataclass(frozen=True, slots=True)
class _BuiltinRegistration:
    registry: AgentToolRegistry
    descriptions: dict[str, str]
    metadata: dict[str, dict[str, Any]]

    def register(self, name: str, handler: ToolHandler, *, category: str, side_effect: str) -> None:
        self.registry.register(
            name,
            description=self.descriptions.get(name, name),
            parameters=TOOL_SCHEMAS[name],
            handler=handler,
            metadata=self.metadata.get(name, {"category": category, "side_effect": side_effect}),
        )

    def finance(self, handlers: SessionHandlers, quant_store: QuantResearchStore) -> None:
        registry = self.registry
        policy_engine = registry.policy_engine

        async def tool_catalog(_: dict[str, Any]) -> dict[str, Any]:
            catalog_snapshot = [dict(item) for item in registry.catalog]
            return aiask_envelope(
                True,
                data={
                    "toolset": policy_engine.toolset,
                    "tools": catalog_snapshot,
                    "count": len(catalog_snapshot),
                },
                error=None,
                tool_name="agent_tool_catalog",
                source_chain=["aiask_agent.tools.safe_catalog"],
            )

        async def quant_research_run(arguments: dict[str, Any]) -> dict[str, Any]:
            return await quant_adapter.quant_research_run(arguments, store=quant_store)

        finance_registrations: tuple[tuple[str, ToolHandler], ...] = (
            ("agent_tool_catalog", tool_catalog),
            ("agent_analyze_stock", akshare_adapter.analyze_stock),
            ("agent_stock_live_quote", akshare_adapter.stock_live_quote),
            ("agent_stock_news_digest", akshare_adapter.stock_news_digest),
            ("agent_governance_check", akshare_adapter.governance_check),
            ("agent_data_validation", akshare_adapter.data_validation),
            ("agent_quant_data_gate", quant_adapter.quant_data_gate),
            ("agent_factor_validation", quant_adapter.factor_validation),
            ("agent_backtest_suite", quant_adapter.backtest_suite),
            ("agent_portfolio_risk", quant_adapter.portfolio_risk),
            ("agent_quant_research_run", quant_research_run),
            ("agent_market_temperature_snapshot", akshare_adapter.market_temperature_snapshot),
            ("agent_market_temperature_cache_readiness", akshare_adapter.market_temperature_cache_readiness),
            ("agent_market_temperature_cache_history", akshare_adapter.market_temperature_cache_history),
            ("agent_market_temperature_industry_history", akshare_adapter.market_temperature_industry_history),
            ("agent_market_temperature_industry_constituents", akshare_adapter.market_temperature_industry_constituents),
            ("agent_market_temperature_forward_validation", akshare_adapter.market_temperature_forward_validation),
            ("agent_factory_status", strategy_factory_adapter.factory_status),
            ("agent_factory_runs", strategy_factory_adapter.factory_runs),
            ("agent_factory_readiness", factory_control_adapter.readiness),
            ("agent_strategy_review_snapshot", strategy_factory_adapter.strategy_review_snapshot),
            ("agent_strategy_domain_events", strategy_factory_adapter.strategy_domain_events),
            ("agent_factory_event_list", strategy_factory_adapter.factory_event_list),
            ("agent_factory_event_preview_tasks", strategy_factory_adapter.factory_event_preview_tasks),
            ("agent_factory_event_lineage", strategy_factory_adapter.factory_event_lineage),
            ("agent_factory_theme_exposure_status", strategy_factory_adapter.factory_theme_exposure_status),
            ("agent_factory_event_outbox_status", strategy_factory_adapter.factory_event_outbox_status),
            ("agent_incubation_factory_status", strategy_factory_adapter.incubation_factory_status),
            ("agent_trade_prediction_status", strategy_factory_adapter.trade_prediction_status),
            ("agent_trade_prediction_outcomes", strategy_factory_adapter.trade_prediction_outcomes),
            ("agent_trade_prediction_matrix", strategy_factory_adapter.trade_prediction_matrix),
            ("agent_stock_radar_status", stock_radar_adapter.status),
            ("agent_stock_radar_candidates", stock_radar_adapter.candidates),
            ("agent_stock_radar_digest", stock_radar_adapter.digest),
            ("agent_action_intent_create", handlers.action_intent_create),
            ("agent_action_intent_get", handlers.action_intent_get),
            ("agent_memory", handlers.memory),
            ("agent_memory_save", handlers.memory_save),
            ("agent_memory_search", handlers.memory_search),
            ("agent_session_search", handlers.session_search),
        )
        for name, handler in finance_registrations:
            if name not in TOOL_SCHEMAS:
                continue
            self.register(name, handler, category="financial_read", side_effect="read_only")

    def general(self, handlers: JobHandlers) -> None:
        registry = self.registry
        policy_engine = registry.policy_engine
        registry.register(
            "agent_code_graph_query",
            description=self.descriptions.get("agent_code_graph_query", "Query the AIASK curated code graph."),
            parameters=TOOL_SCHEMAS["agent_code_graph_query"],
            handler=build_code_graph_query_handler(policy_engine.policy),
            metadata=self.metadata.get(
                "agent_code_graph_query",
                {"category": "general_read", "side_effect": "read_only"},
            ),
        )
        general = build_general_tool_handlers(
            policy_engine.policy,
            state_path=getattr(handlers.sessions, "path", None),
            intent_store=handlers.intents,
        )
        registry._resources.push_async_callback(general.aclose)
        for name, handler in general.items():
            self.register(name, handler, category="general_execute", side_effect="process")
        native = build_native_capability_handlers(
            policy=policy_engine.policy,
            session_store=handlers.sessions,
            intent_store=handlers.intents,
            todo_store=None,
        )
        for name, handler in native.items():
            self.register(name, handler, category="general_read", side_effect="read_only")
        for name, handler in {
            "agent_job_create": handlers.job_create,
            "agent_job_list": handlers.job_list,
            "agent_job_run": handlers.job_run,
            "agent_cronjob": handlers.cronjob,
        }.items():
            self.register(name, handler, category="cron_admin", side_effect="stateful")


def _register_mcp(registry: AgentToolRegistry, mcp: MCPAggregator) -> None:
    for mcp_tool in mcp.financial_tools():
        wrapped_name = mcp_tool["wrapped_name"]
        raw_tool_name = str(mcp_tool.get("name") or "")
        if mcp_tool_is_live_broker_trade_risk(mcp_tool):
            continue

        registry.register(
            wrapped_name,
            description=mcp_tool["description"],
            parameters=mcp_tool["parameters"],
            handler=bind_mcp_handler(
                mcp,
                tool_name=wrapped_name,
                raw_name=raw_tool_name,
                raw_side_effect=mcp_tool.get("side_effect"),
            ),
            metadata=mcp_tool_metadata(mcp_tool),
        )


def _register_plugins(
    registry: AgentToolRegistry, plugin_manager: NativePluginManager, intents: ActionIntentStore
) -> None:
    for plugin_tool in plugin_manager.tool_definitions():
        wrapped_name = plugin_tool["name"]
        plugin_name = str(plugin_tool["plugin"])
        plugin_kind = str(plugin_tool.get("kind") or "tool")
        raw_tool = str(plugin_tool.get("tool") or "")
        plugin_side_effect = plugin_side_effect_descriptor(
            plugin_tool.get("side_effect") or "stateful",
            tool_name=wrapped_name,
            plugin=plugin_name,
            kind=plugin_kind,
        )

        registry.register(
            wrapped_name,
            description=plugin_tool["description"],
            parameters=plugin_tool["parameters"],
            handler=bind_plugin_handler(
                plugin_manager,
                intents,
                tool_name=wrapped_name,
                plugin=plugin_name,
                raw_name=raw_tool,
                kind=plugin_kind,
                side_effect=plugin_side_effect,
            ),
            metadata={
                "capability": "dynamic_plugin_tools",
                "category": "plugins",
                "side_effect": plugin_side_effect,
                "plugin": plugin_name,
            },
        )


def build_default_tool_registry(
    intent_store: ActionIntentStore | None = None,
    *,
    policy_engine: ToolPolicyEngine | None = None,
    session_store: AgentSessionStore | None = None,
    memory_store: FinancialMemoryStore | None = None,
    job_store: AgentJobStore | None = None,
    mcp_aggregator: MCPAggregator | None = None,
) -> AgentToolRegistry:
    assert_safe_catalog_names(item["name"] for item in FINANCE_SAFE_TOOL_CATALOG)
    policy_engine = policy_engine or ToolPolicyEngine(build_policy_from_env())
    registry = AgentToolRegistry(policy_engine=policy_engine)
    intents = intent_store or ActionIntentStore()
    registry.intent_store = intents
    sessions = session_store or AgentSessionStore()
    memories = memory_store or FinancialMemoryStore(getattr(sessions, "path", None))
    jobs = job_store or AgentJobStore(getattr(sessions, "path", None))
    mcp = mcp_aggregator or MCPAggregator()
    quant_store = QuantResearchStore(getattr(sessions, "path", None))

    builtins = _BuiltinRegistration(registry, tool_descriptions(), registration_metadata())
    builtins.finance(SessionHandlers(intents, sessions, memories), quant_store)
    if policy_engine.policy.general_tools_enabled and policy_engine.toolset == GENERAL_FULL_TOOLSET:
        builtins.general(JobHandlers(intents, sessions, jobs))
    _register_mcp(registry, mcp)
    if policy_engine.policy.general_tools_enabled and policy_engine.toolset == GENERAL_FULL_TOOLSET:
        _register_plugins(registry, NativePluginManager(), intents)
    return registry
