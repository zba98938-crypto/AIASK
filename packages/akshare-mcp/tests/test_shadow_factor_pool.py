"""A shadow may read an existing factor pool, but never bootstrap or repair its schema."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def bound_research(db):
    from akshare_mcp.services.factor_mining_factory.api import get_factor_pool_gateway
    from strategy_factory.api import StrategyFactoryScheduler
    from strategy_factory.api.facade import ResearchPlaneRunner
    from strategy_factory.api.runtime import RuntimeProviders, compose_runtime

    providers = RuntimeProviders(
        db_provider=lambda: db,
        factor_scheduler=lambda: SimpleNamespace(status=lambda: {}),
        factor_pool_gateway=get_factor_pool_gateway,
    )
    deps = compose_runtime(providers, db=db)
    owner = StrategyFactoryScheduler(dependencies=deps)
    pkg = SimpleNamespace(MarketOpportunityScanner=object)
    services = owner.research_services(pkg, db=db, read_only=True)
    return owner, ResearchPlaneRunner(services, pkg), deps


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", [False, True])
async def test_bound_shadow_builder_neither_initializes_nor_creates_or_commits_tables(existing):
    from akshare_mcp.services.factor_mining_factory.pool.storage import FACTOR_POOL_DDL

    with closing(sqlite3.connect(":memory:")) as connection:
        if existing:
            connection.executescript(FACTOR_POOL_DDL)
            connection.execute("""INSERT INTO factor_pool_active
                (factor_id,name,family,status,expression_dsl,inputs,fitness,admission_grade,validation_summary)
                VALUES ('f','approved_momentum','momentum','active','ts_mean(close, 20)','["close"]',1.25,'A',
                '{"quality_status":"promoted"}')""")
            connection.commit()
        before = list(connection.iterdump())
        connection.execute("BEGIN")
        statements = []
        connection.set_trace_callback(statements.append)
        host = SimpleNamespace(connection=connection, initialize=AsyncMock())
        owner, runner, deps = bound_research(host)
        gateway = deps.adapters.factor_research
        snapshot = {"date": "2026-12-21"}
        try:
            await runner.build_factor_research_artifact(gateway, host, snapshot)
            host.initialize.assert_not_called()
            assert statements and all(sql.lstrip().lower().startswith("select ") for sql in statements), statements
            assert list(connection.iterdump()) == before and connection.in_transaction
            assert snapshot == {"date": "2026-12-21"}
            assert deps.providers.factor_pool_gateway()._factory is None
            if existing:
                rows = await deps.providers.factor_pool_gateway().get_active_factors(read_only=True)
                assert [row["name"] for row in rows] == ["approved_momentum"]
            # A shadow must not populate the writable builder's result cache.
            await gateway.raw_builder._load_factory_pool_factors()
            assert host.initialize.await_count >= 1
            assert connection.execute("SELECT count(*) FROM factor_pool_active").fetchone() == (int(existing),)
        finally:
            await owner.shutdown()


@pytest.mark.asyncio
async def test_bound_shadow_pool_must_not_trigger_lazy_writable_initialization(tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from akshare_mcp.services.factor_mining_factory.api import get_factor_pool_gateway

    path = tmp_path / "unopened.db"
    db = SQLiteAdapter(path)
    pool = get_factor_pool_gateway(db_provider=lambda: db)
    try:
        assert await pool.get_active_factors(read_only=True) == []
        assert await pool.get_active_factors(read_only=True, include_quarantine=True) == []
        assert not path.exists() and db.connection is None
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_unopened_writable_adapter_cannot_be_bootstrapped_by_shadow_artifact_reads(tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema

    register_factory_schema()
    path = tmp_path / "unopened-shadow.db"
    db = SQLiteAdapter(path)
    owner, runner, deps = bound_research(db)
    try:
        from strategy_factory.api import DataCollector

        with pytest.raises(RuntimeError, match="read_only_requires_open_database"):
            await runner.build_factor_research_artifact(deps.adapters.factor_research, db, {"date": "2026-12-21"})
        assert not path.exists() and db.connection is None
        with pytest.raises(RuntimeError, match="read_only_requires_open_database"):
            await DataCollector().collect(db, read_only=True)
        assert not path.exists() and db.connection is None
        result = await owner.run_once(execution_mode="stock_first_observe_shadow")
        assert result["status"] == "failed"
        assert "read_only_requires_open_database" in result["runtime_boundary"]["blocking_reason_codes"]
        assert not path.exists() and db.connection is None
    finally:
        await owner.shutdown()
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("memory", [True, False])
async def test_open_memory_and_lazy_read_only_hosts_can_build_shadow_artifacts(tmp_path, memory):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema

    register_factory_schema()
    path = ":memory:" if memory else tmp_path / "opened-host.db"
    db = SQLiteAdapter(path)
    await db.initialize()
    if not memory:
        await db.close()
        db = SQLiteAdapter(path, read_only=True)
    owner, runner, deps = bound_research(db)
    try:
        assert db.requires_writable_bootstrap is False
        changes = db.connection.total_changes if memory else 0
        result = await runner.build_factor_research_artifact(deps.adapters.factor_research, db, {"date": "2026-12-21"})
        assert isinstance(result["summary"], dict)
        assert db.connection.total_changes == changes
        if not memory:
            assert db.connection.execute("PRAGMA query_only").fetchone()[0] == 1
    finally:
        await owner.shutdown()
        await db.close()
