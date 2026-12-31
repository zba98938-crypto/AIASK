"""Production AKShare bindings must honor the database selected for this run."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest


class MemoryHost:
    def __init__(self, name):
        self.name = name
        self.events = []
        self.opened = 0

    async def initialize(self):
        self.opened += 1

    async def get_index_klines(self, code, *, limit):
        return [{"host": self.name, "code": code, "limit": limit}]

    async def save_strategy_domain_event(self, event):
        self.events.append(event)


@pytest.fixture
def host(monkeypatch):
    import aiask_quant_core.storage as core
    import akshare_mcp.storage as legacy
    from akshare_mcp.adapters.strategy_factory_runtime import build_strategy_factory_providers
    from strategy_factory.api.runtime import RuntimeProviders

    source = build_strategy_factory_providers()
    foreign = MemoryHost("default")
    monkeypatch.setattr(core, "get_db", lambda: foreign)
    monkeypatch.setattr(legacy, "get_db", lambda: foreign)
    return RuntimeProviders(
        db_provider=lambda: foreign,
        index_kline_provider=source.index_kline_provider,
        factor_pool_gateway=source.factor_pool_gateway,
        factor_mining_support_factory=source.factor_mining_support_factory,
    )


@pytest.mark.asyncio
async def test_composition_binds_index_fallback_to_each_selected_db(host):
    from strategy_factory.api.runtime import compose_runtime

    left, right = MemoryHost("left"), MemoryHost("right")
    a = compose_runtime(host, db=left)
    b = compose_runtime(host, db=right)
    try:
        for runtime, expected in ((a, left), (b, right), (a, left)):
            data = await runtime.providers.index_kline_provider("000001", limit=7)
            assert data["data"] == [{"host": expected.name, "code": "000001", "limit": 7}]
            assert runtime.providers.db_provider() is expected
    finally:
        await a.aclose()
        await b.aclose()


@pytest.mark.asyncio
async def test_composed_factor_gateway_reads_and_writes_the_same_database(host):
    from strategy_factory.api.runtime import compose_runtime

    selected = MemoryHost("selected")
    dependencies = compose_runtime(host, db=selected)
    try:
        gateway = dependencies.providers.factor_pool_gateway()
        await gateway.report_factor_performance("f", "s", {"realized_ic": 0.25})
        assert [event["strategy_id"] for event in selected.events] == ["s"]
        assert host.db_provider().events == []
        assert await gateway._get_factory()._get_db() is selected
        assert dependencies.providers.factor_pool_gateway() is gateway
    finally:
        await dependencies.aclose()


@pytest.mark.asyncio
async def test_mining_factories_and_prompt_data_are_per_host(host, monkeypatch):
    from akshare_mcp.services import factor_llm_provider, factor_prompt_builder
    from akshare_mcp.services.factor_mining_factory.engines.base import SearchBudget
    from strategy_factory.runtime import build_factor_mining_runtime

    visited = []

    async def build_prompt(db, *args, **kwargs):
        visited.append(db.name)
        return {"prompt": "local"}

    async def generate(*args, **kwargs):
        return {"candidates": []}

    monkeypatch.setattr(factor_prompt_builder, "build_factor_mining_prompt", build_prompt)
    offline = SimpleNamespace(is_enabled=lambda: True, generate_candidates=generate)
    monkeypatch.setattr(factor_llm_provider, "get_factor_llm_provider", lambda: offline)
    left, right = MemoryHost("left"), MemoryHost("right")
    a = build_factor_mining_runtime(providers=replace(host, db_provider=lambda: left))
    b = build_factor_mining_runtime(providers=replace(host, db_provider=lambda: right))
    assert a._support is not b._support
    for runtime, target in ((a, left), (b, right), (a, left)):
        assert await runtime._provider.get_db() is target
        engine = runtime._support._engine_scheduler._engines["llm_primary"]
        await engine._generation_chain(SimpleNamespace(codes=["000001"]), SearchBudget())
    assert visited == ["left", "right", "left"]
    assert host.db_provider().opened == 0


@pytest.mark.asyncio
async def test_mining_quality_runners_read_the_database_of_the_cycle(host, monkeypatch):
    from akshare_mcp.services.factor_mining_factory import qc_pipeline
    from akshare_mcp.services.factor_mining_factory.factory import FactorMiningFactory
    from akshare_mcp.services.factor_mining_factory.pool import storage
    from akshare_mcp.services.factors import analysis, robustness

    selected = MemoryHost("active")
    factory = FactorMiningFactory()
    queries = []

    async def context(**kwargs):
        return SimpleNamespace(validation_codes=[str(i) for i in range(120)])

    async def load(db, **kwargs):
        return [{"name": "momentum", "status": "active"}]

    async def save(db, row):
        assert db is selected

    async def read(**kwargs):
        queries.append(kwargs["db"].name)
        return {"success": False, "data": {}}

    monkeypatch.setattr(factory, "_build_mining_context", context)
    monkeypatch.setattr(qc_pipeline, "qc_pipeline_enabled", lambda: True)
    monkeypatch.setattr(storage, "load_factor_pool_from_db", load)
    monkeypatch.setattr(storage, "save_factor_to_pool", save)
    for module in (analysis, robustness):
        monkeypatch.setattr(module, "get_db", host.db_provider)
        monkeypatch.setattr(module, "_prefetch_market_data", read)
    monkeypatch.setattr(analysis, "_build_factor_return_panels", read)
    result = await factory._run_qc_pipeline(selected)
    assert result["processed"] == 1
    assert queries == ["active", "active", "active"]


@pytest.mark.asyncio
async def test_direct_components_accept_bound_or_raw_host_providers(host):
    from strategy_factory.api import DataCollector, StrategySubmitter
    from strategy_factory.api.runtime import compose_runtime

    selected = MemoryHost("explicit")
    providers = replace(host, db_provider=lambda: selected)
    composed = compose_runtime(providers)
    try:
        for source in (providers, composed.providers):
            collector = DataCollector(providers=source)
            assert (await collector._load_index_klines("000001"))[0]["host"] == "explicit"
            submitter = StrategySubmitter(providers=source)
            gateway = submitter.feedback.gateway()
            await gateway.report_factor_performance("one", "direct", {"realized_ic": 0.0})
        assert [event["strategy_id"] for event in selected.events] == ["direct", "direct"]
        assert submitter.feedback.gateway() is composed.providers.factor_pool_gateway()
        assert host.db_provider().events == []
    finally:
        await composed.aclose()


@pytest.mark.asyncio
async def test_legacy_research_reads_its_argument_database(host, monkeypatch):
    from strategy_factory.api import FactorResearchBuilder
    from strategy_factory.application.research.factor_research_builder import FactorResearchBuilder as Builder
    from strategy_factory.infrastructure import runtime_services

    async def probe(self, db, snapshot):
        await self.pool_provider().report_factor_performance("one", "research", {"realized_ic": 0.0})

    monkeypatch.setattr(Builder, "build", probe)
    old = runtime_services.registered_runtime_providers()
    selected = MemoryHost("research")
    try:
        runtime_services.clear_runtime_services()
        runtime_services.configure_runtime_services(**host.as_kwargs())
        await FactorResearchBuilder.build(selected, {})
        assert [event["strategy_id"] for event in selected.events] == ["research"]
        assert host.db_provider().events == []
    finally:
        runtime_services.clear_runtime_services()
        runtime_services.configure_runtime_services(**old)
