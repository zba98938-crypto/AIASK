from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest


def make_providers(name):
    from strategy_factory.api.runtime import RuntimeProviders

    class Pool:
        async def get_active_factors(self, **kwargs):
            await asyncio.sleep(0)
            return [{"name": name}]

    class Queries:
        async def active_pool(self, **kwargs):
            return {"active_pool": {"count": 1, "name": name}}

    db = object()
    return RuntimeProviders(
        db_provider=lambda: db, factor_pool_gateway=Pool,
        factor_scheduler=lambda: SimpleNamespace(status=lambda: {"runtime": name}),
        factor_research_queries=Queries(),
        sentiment_analyzer=SimpleNamespace(label=name),
        strategy_lifecycle_shared_runtime=SimpleNamespace(build_incubation_overview=None),
    )


@pytest.mark.asyncio
async def test_two_explicit_hosts_keep_separate_db_queries_cache_and_lifecycle():
    from strategy_factory.api import get_strategy_factory_scheduler
    from strategy_factory.api.runtime import build_scheduler_runtime_kwargs, compose_runtime

    closed = []

    async def close_a():
        await asyncio.sleep(0)
        closed.append("A")

    instant = datetime(2026, 1, 2, 1, 45, tzinfo=timezone.utc)
    a, b = make_providers("A"), make_providers("B")
    left = compose_runtime(a, clock=lambda tz: instant.astimezone(tz), close_callbacks=(close_a,))
    right = compose_runtime(b, cancelled=lambda: True, close_callbacks=(lambda: closed.append("B"),))
    sa = get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(dependencies=left))
    sb = get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(dependencies=right))
    assert sa is not sb
    assert get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(dependencies=left)) is sa
    assert sa._load_db() is a.db_provider() and sb._load_db() is b.db_provider()
    assert sa._metrics.uptime_start == instant.astimezone(sa._market_timezone).isoformat()
    assert sa._get_factor_research_gateway().status() == {"runtime": "A"}
    assert sb._get_factor_research_gateway().status() == {"runtime": "B"}

    async def read(scheduler):
        builder = scheduler._get_factor_research_gateway().raw_builder
        result = await builder._load_factory_pool_factors()
        pool = await builder._load_governed_candidate_pool({})
        return result[0]["name"], pool["active_pool"]["name"]

    assert await asyncio.gather(read(sa), read(sb)) == [("A", "A"), ("B", "B")]
    assert await asyncio.gather(read(sb), read(sa)) == [("B", "B"), ("A", "A")]
    with pytest.raises(asyncio.CancelledError):
        await sb.run_once()
    await asyncio.gather(sa.shutdown(), sa.shutdown(), left.aclose())
    assert closed == ["A"]
    await sb.shutdown()
    assert closed == ["A", "B"]


@pytest.mark.asyncio
async def test_runtime_closes_only_owned_resources_in_reverse_order_even_on_failure():
    from strategy_factory.api.runtime import compose_runtime

    calls = []

    async def fail():
        calls.append(2)
        raise RuntimeError("close failed")

    def first():
        calls.append(1)

    runtime = compose_runtime(make_providers("A"), close_callbacks=(first, fail, first))
    with pytest.raises(RuntimeError, match="close failed"):
        await runtime.aclose()
    await runtime.aclose()
    assert calls == [2, 1]


def test_explicit_bootstrap_replaces_only_future_bindings_and_rejects_partial_hosts(monkeypatch):
    import sys
    from strategy_factory.api.runtime import build_scheduler_runtime_kwargs
    from strategy_factory.infrastructure import runtime_services as registry
    from strategy_factory.runtime.default_bootstrap import ensure_default_runtime_services as ensure

    before = registry.registered_runtime_providers()
    calls = []
    first, second = make_providers("A"), make_providers("B")

    def configure_b():
        calls.append("B")
        registry.configure_runtime_services(**second.as_kwargs())

    def incomplete():
        registry.configure_runtime_services(db_provider=first.db_provider)

    module = SimpleNamespace(configure=configure_b, incomplete=incomplete, bad=False)
    monkeypatch.setitem(sys.modules, "fixture_host", module)
    required = ("db_provider", "factor_scheduler")
    try:
        registry.clear_runtime_services()
        registry.configure_runtime_services(**first.as_kwargs())
        left = build_scheduler_runtime_kwargs()["dependencies"]
        for _ in range(2):
            ensure(configurator_path="  fixture_host:configure  ", required_providers=required)
        assert calls == ["B"]
        right = build_scheduler_runtime_kwargs()["dependencies"]
        assert left.adapters.factor_research.status() == {"runtime": "A"}
        assert right.adapters.factor_research.status() == {"runtime": "B"}
        for path, error in (("", ValueError), ("fixture_host:bad", TypeError),
                            ("fixture_host:incomplete", RuntimeError)):
            with pytest.raises(error):
                ensure(configurator_path=path, required_providers=required)
            assert registry.registered_runtime_providers()["db_provider"] is second.db_provider
    finally:
        registry.clear_runtime_services()
        registry.configure_runtime_services(**before)


def test_explicit_runtime_requires_capabilities_and_freezes_legacy_bindings():
    from strategy_factory.api.runtime import RuntimeProviders, compose_runtime, build_scheduler_runtime_kwargs
    from strategy_factory.infrastructure import runtime_services as legacy

    with pytest.raises(RuntimeError, match="missing_provider=db_provider"):
        compose_runtime(RuntimeProviders())
    before = legacy.registered_runtime_providers()
    try:
        source = make_providers("A")
        legacy.clear_runtime_services()
        legacy.configure_runtime_services(**source.as_kwargs())
        other = object()
        legacy_kwargs = build_scheduler_runtime_kwargs(db=other)
        assert legacy_kwargs["db_provider"]() is other
        first = legacy_kwargs["dependencies"]
        legacy.configure_runtime_services(**make_providers("B").as_kwargs())
        second = build_scheduler_runtime_kwargs()["dependencies"]
        assert first.providers.sentiment_analyzer.label == "A"
        assert second.providers.sentiment_analyzer.label == "B"
        assert first.adapters.factor_research.status()["runtime"] == "A"
    finally:
        legacy.clear_runtime_services()
        legacy.configure_runtime_services(**before)


def test_supports_and_bootstrap_accept_explicit_providers_without_registry(monkeypatch):
    from dataclasses import replace
    from strategy_factory.api.runtime import RuntimeProviders
    from strategy_factory.runtime import (
        build_factor_mining_runtime, build_signal_tracker_runtime,
        build_market_event_ingest_runtime, build_incubation_runtime,
    )
    from strategy_factory.runtime.standalone_providers import build_standalone_provider_kwargs
    from strategy_factory.infrastructure import runtime_services

    def forbidden(*args, **kwargs):
        raise AssertionError("must use only the selected providers")

    monkeypatch.setattr(runtime_services, "_required", forbidden)
    monkeypatch.setattr(runtime_services, "_optional", forbidden)
    providers = RuntimeProviders(**build_standalone_provider_kwargs())
    for builder in (build_factor_mining_runtime, build_signal_tracker_runtime, build_market_event_ingest_runtime, build_incubation_runtime):
        runtime = builder(providers=providers)
        assert runtime.preflight()["available"] is True
    with pytest.raises(RuntimeError, match="missing_provider=factor_mining_support_factory"):
        build_factor_mining_runtime(providers=replace(providers, factor_mining_support_factory=None))


@pytest.mark.asyncio
async def test_collector_and_submitter_receive_bound_host_without_any_registry_lookups(monkeypatch):
    from dataclasses import replace
    from strategy_factory.api.runtime import compose_runtime, build_scheduler_runtime_kwargs
    from strategy_factory.api import get_strategy_factory_scheduler
    from strategy_factory.application.runtime import get_strategy_factory_package
    from strategy_factory.infrastructure import runtime_services

    async def bars(code, **kwargs):
        return [{"close": 0.15}]

    def forbidden(*args, **kwargs):
        pytest.fail("a composed runtime must never ask the registry for another service")

    host = replace(make_providers("first"), index_kline_provider=bars)
    monkeypatch.setattr(runtime_services, "_required", forbidden)
    monkeypatch.setattr(runtime_services, "_optional", forbidden)
    runtime = compose_runtime(host)
    scheduler = get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(dependencies=runtime))
    package = get_strategy_factory_package()
    collector = scheduler._build_collector(package)
    assert collector._get_sentiment_analyzer() is host.sentiment_analyzer
    assert await collector._load_index_klines("123456") == [{"close": 0.15}]
    submitter = scheduler._build_submitter(package)
    assert await submitter.feedback.gateway().get_active_factors() == [{"name": "first"}]
    await scheduler.shutdown()


def test_application_never_reads_runtime_registry():
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src/strategy_factory/application"
    forbidden = {"runtime_services", "mcp_services", "composition"}
    violations = []
    for file in root.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_bytes())):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            sources = [item.name for item in node.names]
            if isinstance(node, ast.ImportFrom):
                sources.append(node.module or "")
            if any(source.split(".")[-1] in forbidden for source in sources):
                violations.append((file.name, node.lineno))
    assert not violations, violations


@pytest.mark.asyncio
async def test_legacy_scheduler_reuses_dispatch_owner_for_same_db_only():
    from strategy_factory.api import DataCollector, StrategySubmitter, get_strategy_factory_scheduler
    from strategy_factory.api.runtime import build_scheduler_runtime_kwargs
    from strategy_factory.infrastructure import runtime_services as legacy

    saved = legacy.registered_runtime_providers()
    try:
        legacy.clear_runtime_services()
        providers = make_providers("one")
        legacy.configure_runtime_services(**providers.as_kwargs())
        db = providers.db_provider()
        first = get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(db=db))
        again = get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(db=db))
        assert again is first
        for_default = get_strategy_factory_scheduler()
        assert for_default is first
        collector, submitter = DataCollector(), StrategySubmitter()
        legacy.configure_runtime_services(**make_providers("two").as_kwargs())
        second = get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(db=db))
        assert first is not second
        assert second._get_factor_research_gateway().status()["runtime"] == "two"
        assert first._get_factor_research_gateway().status()["runtime"] == "one"
        assert collector._get_sentiment_analyzer().label == "one"
        assert submitter.providers is not second.providers
        assert (await submitter.feedback.gateway().get_active_factors())[0]["name"] == "one"
        await first.shutdown()
        await second.shutdown()
    finally:
        legacy.clear_runtime_services()
        legacy.configure_runtime_services(**saved)


@pytest.mark.asyncio
async def test_legacy_aliases_preserve_standalone_provider_api_and_shutdown_cancellation():
    from strategy_factory.api.runtime import compose_runtime
    from strategy_factory.application.incubation.provider import IncubationRuntimeSupport
    from strategy_factory.runtime.standalone_providers import StandaloneIncubationSupport

    standalone = StandaloneIncubationSupport(lambda: pytest.fail("read only must not construct a writeable db"))
    assert isinstance(standalone, IncubationRuntimeSupport)
    for method in vars(IncubationRuntimeSupport):
        if not method.startswith("_"):
            assert callable(getattr(standalone, method, None)), method
    assert await standalone.get_read_only_db() is None
    assert (await standalone.run_accelerator(object(), [], {}))["status"] == "skipped"
    entered, release = asyncio.Event(), asyncio.Event()
    done = []

    async def close():
        entered.set()
        await release.wait()
        done.append("resource")

    runtime = compose_runtime(make_providers("own"), close_callbacks=(close,))
    waiter = asyncio.create_task(runtime.aclose())
    await asyncio.wait_for(entered.wait(), timeout=2)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    await runtime.aclose()
    assert done == ["resource"]
