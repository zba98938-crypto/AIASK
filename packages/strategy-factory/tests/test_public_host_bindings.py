"""Direct public entry points must capture their own host before the first await."""

from __future__ import annotations

from datetime import time
from types import SimpleNamespace

import pytest


@pytest.fixture
def registry():
    from strategy_factory.infrastructure import runtime_services

    saved = runtime_services.registered_runtime_providers()
    runtime_services.clear_runtime_services()
    try:
        yield runtime_services
    finally:
        runtime_services.clear_runtime_services()
        runtime_services.configure_runtime_services(**saved)


@pytest.mark.parametrize("entry", ["constructor", "getter"])
def test_direct_scheduler_snapshots_registered_db_and_services(entry, registry):
    from strategy_factory import StrategyFactoryScheduler, get_strategy_factory_scheduler

    original, replacement = object(), object()
    first, second = object(), object()
    registry.configure_runtime_services(db_provider=lambda: original, sentiment_analyzer=first)
    scheduler = (StrategyFactoryScheduler(time(9, 17)) if entry == "constructor"
                 else get_strategy_factory_scheduler(run_time=time(9, 17)))
    registry.configure_runtime_services(db_provider=lambda: replacement, sentiment_analyzer=second)
    assert isinstance(scheduler, StrategyFactoryScheduler)
    assert scheduler._load_db() is original
    assert scheduler.run_time == time(9, 17)
    assert scheduler.providers.sentiment_analyzer is first
    assert get_strategy_factory_scheduler()._load_db() is replacement


def test_clear_detaches_old_scheduler_even_for_identical_bindings(registry):
    from strategy_factory.api import StrategyFactoryScheduler, get_strategy_factory_scheduler
    from strategy_factory.api.runtime import build_scheduler_runtime_kwargs

    db = object()

    def provide_db():
        return db

    registry.configure_runtime_services(db_provider=provide_db)
    first = get_strategy_factory_scheduler()
    first.last_result = {"run_id": "old-host"}
    assert isinstance(first, StrategyFactoryScheduler)
    assert get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(db=db)) is first
    assert get_strategy_factory_scheduler(run_time=None) is first
    registry.clear_runtime_services()
    registry.configure_runtime_services(db_provider=provide_db)
    second = get_strategy_factory_scheduler()
    assert second is not first
    assert second.last_result != first.last_result
    assert second._load_db() is first._load_db() is db
    assert StrategyFactoryScheduler() is not second


def test_explicit_databases_do_not_mutate_running_scheduler(registry):
    from strategy_factory.api import get_strategy_factory_scheduler

    a, b = object(), object()
    pool = object()
    registry.configure_runtime_services(factor_pool_gateway=lambda: pool)

    def provide_a():
        return a

    left = get_strategy_factory_scheduler(db_provider=provide_a)
    assert get_strategy_factory_scheduler(db_provider=provide_a) is left
    right = get_strategy_factory_scheduler(db_provider=lambda: b)
    assert left is not right
    assert left._load_db() is a and right._load_db() is b
    assert left.providers.factor_pool_gateway() is pool


@pytest.mark.asyncio
async def test_direct_pipeline_snapshots_submitter_and_compiler_together(registry, monkeypatch):
    from strategy_factory.api.quality_reporting import run_gated_submission_pipeline
    from strategy_factory.application import quality_gates
    from strategy_factory.application.submitter import StrategySubmitter

    original, replacement = object(), object()
    selected = []

    def compiler():
        pass

    async def screen(*args, **kwargs):
        selected.append(kwargs["dsl_compiler"])
        registry.configure_runtime_services(factor_pool_gateway=lambda: replacement)
        return {"passed": []}

    async def deduplicate(rows, db):
        return rows

    async def submit(self, candidates, snapshot, db):
        selected.append(self.feedback.gateway())
        return {"submitted": 0}

    registry.configure_runtime_services(strategy_dsl_compiler=compiler, factor_pool_gateway=lambda: original)
    monkeypatch.setattr(quality_gates.get_strategy_factory_package(), "run_gated_filter", screen)
    monkeypatch.setattr(StrategySubmitter, "submit", submit)
    await run_gated_submission_pipeline([], {}, object(), deduplicator=SimpleNamespace(deduplicate=deduplicate))
    assert selected == [compiler, original]


@pytest.mark.asyncio
async def test_direct_pipeline_keeps_explicit_submitter(registry):
    from strategy_factory.api.quality_reporting import run_gated_submission_pipeline

    calls = []

    async def submit(candidates, snapshot, db):
        calls.append(db)
        return {"submitted": 0}

    async def screen(*args, **kwargs):
        return {"passed": []}

    async def deduplicate(rows, db):
        return rows

    db = object()
    await run_gated_submission_pipeline([], {}, db, gated_runner=screen,
                                        submitter=SimpleNamespace(submit=submit),
                                        deduplicator=SimpleNamespace(deduplicate=deduplicate))
    assert calls == [db]


@pytest.mark.asyncio
async def test_mining_respects_explicit_db_and_preserves_legacy_factory_signatures(registry):
    from strategy_factory.api.runtime import RuntimeProviders, compose_runtime
    from strategy_factory.runtime import build_factor_mining_runtime
    from strategy_factory.runtime.standalone_providers import build_standalone_provider_kwargs

    db = object()
    arguments = build_standalone_provider_kwargs()
    arguments["db_provider"] = lambda: db
    providers = RuntimeProviders(**arguments)
    standalone = build_factor_mining_runtime(providers=providers)
    assert await standalone._provider.get_db() is db

    async def index(code, *, limit):
        return [code, limit]

    legacy = RuntimeProviders(db_provider=lambda: db, factor_mining_support_factory=lambda: standalone._support,
                              index_kline_provider=index, factor_pool_gateway=lambda: "pool")
    assert build_factor_mining_runtime(providers=legacy)._support is standalone._support
    bound = compose_runtime(legacy)
    try:
        assert await bound.providers.index_kline_provider("code", limit=7) == ["code", 7]
        assert bound.providers.factor_pool_gateway() == "pool"
    finally:
        await bound.aclose()


def test_interleaved_dispatch_lookups_keep_live_owners_without_pinning_replaced_hosts(registry):
    import gc
    import weakref

    from strategy_factory.api import get_strategy_factory_scheduler
    from strategy_factory.api.runtime import build_scheduler_runtime_kwargs

    db_a, db_b = object(), object()

    def owner(database):
        return get_strategy_factory_scheduler(**build_scheduler_runtime_kwargs(db=database))

    a, b = owner(db_a), owner(db_b)
    assert owner(db_a) is a
    assert owner(db_b) is b
    standby = weakref.ref(a)
    del a
    gc.collect()
    assert standby() is None
    registry.clear_runtime_services()
    assert owner(db_b) is not b
