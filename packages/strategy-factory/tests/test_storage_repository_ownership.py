"""Factory, paper, vector and market repositories share one SQLite transaction."""

from contextlib import closing
from datetime import date
import sqlite3

import pytest

from aiask_quant_core.storage import SQLiteAdapter
from strategy_factory.infrastructure.factory_repository import build_factory_repository


@pytest.mark.asyncio
async def test_repository_writes_and_nested_rollback_share_the_outer_handle(tmp_path):
    db = SQLiteAdapter(tmp_path / "repositories.sqlite")
    try:
        async with db.acquire() as handle:
            for repository in (db.factory, db.paper_ledger, db.market, db.vector):
                async with repository.acquire() as shared:
                    assert shared is handle
            with pytest.raises(RuntimeError, match="abort all"):
                async with handle.transaction():
                    await db.factory.save_strategy({"id": "trial", "params": {"threshold": 0}})
                    await db.paper_ledger.save_paper_account({"id": "a", "strategy_id": "trial"})
                    await db.vector.save_vector_collection({"collection_name": "trial", "vector_dim": 3})
                    await db.save_factor_ic("value", "20", date(2026, 1, 1), 0.0)
                    assert (await db.market.get_factor_ic_history("value"))[0]["ic_value"] == 0.0
                    assert (await build_factory_repository(db).get_strategy("trial"))["params"] == {"threshold": 0}
                    assert (await db.get_paper_account("a"))["current_capital"] == 0
                    assert (await db.get_vector_collection("trial"))["vector_dim"] == 3
                    with pytest.raises(ValueError, match="abort nested"):
                        async with handle.transaction():
                            await db.paper_ledger.save_paper_account({"id": "b"})
                            raise ValueError("abort nested")
                    assert await db.get_paper_account("b") is None
                    assert await db.get_paper_account("a") is not None
                    await db.save_strategy({"id": "after"})
                    raise RuntimeError("abort all")
        assert await db.factory.get_strategy("trial") is None
        assert await db.get_strategy("after") is None
        assert await db.paper_ledger.get_paper_account("a") is None
        assert await db.vector.get_vector_collection("trial") is None
        assert await db.market.get_factor_ic_history("value") == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_history_opens_with_same_rows_and_aggregate_shapes(tmp_path):
    path = tmp_path / "历史.sqlite"
    before = SQLiteAdapter(path)
    try:
        await before.initialize()
        await before.save_strategy({"id": "fixture", "params": {"limit": 0, "risk": None}, "tags": ["旧"]})
        await before.save_paper_account({"id": "a", "strategy_id": "fixture", "current_capital": 0})
        await before.save_paper_order({"account_id": "a", "strategy_id": "fixture", "code": "000001",
                                       "direction": "buy", "shares": 100, "price": 2, "status": "filled"})
        await before.save_paper_trade({"id": "trade", "account_id": "a", "strategy_id": "fixture",
                                       "stock_code": "000001", "trade_type": "buy", "quantity": 100,
                                       "price": 2, "amount": 200, "trade_time": "2026-01-01 09:30:00"})
        await before.save_paper_nav({"account_id": "a", "nav_date": "2026-01-01", "total_value": 200})
        expected_strategy = await before.get_strategy("fixture")
        expected_trades = await before.list_strategy_paper_trades("fixture")
        expected_nav = await before.get_paper_nav_rows("a")
    finally:
        await before.close()

    # A historical owner string may differ without changing the SQL identity.
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("UPDATE mcp_schema_migrations SET source_module='historical' WHERE namespace='app_core'")
        ledger = raw.execute("SELECT * FROM mcp_schema_migrations WHERE namespace='app_core' ORDER BY migration_key").fetchall()
    db = SQLiteAdapter(path)
    try:
        assert await db.factory.get_strategy("fixture") == expected_strategy
        assert expected_strategy["params"] == {"limit": 0, "risk": None}
        assert await db.paper_ledger.list_strategy_paper_trades("fixture") == expected_trades
        assert await db.paper_ledger.get_paper_nav_rows("a") == expected_nav
        assert await db.paper_ledger.get_paper_order_summary("a") == {
            "total_orders": 1, "filled_orders": 1, "total_trades": 1, "trade_amount": 200.0,
        }
        assert (await db.paper_ledger.get_paper_account_by_strategy("fixture"))["current_capital"] == 0
        assert not hasattr(db.factory, "get_klines")
        assert not hasattr(db.factory, "save_paper_account")
        assert not hasattr(db.paper_ledger, "save_strategy")
        assert not hasattr(db.market, "save_factor_ic")
        assert not hasattr(db.vector, "save_strategy")
    finally:
        await db.close()
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT * FROM mcp_schema_migrations WHERE namespace='app_core' ORDER BY migration_key").fetchall() == ledger


@pytest.mark.asyncio
async def test_execution_gate_is_bound_to_repository_not_process(tmp_path):
    from aiask_quant_core.storage import StorageContext

    def context(status):
        return StorageContext(execution_audit_gate_evaluator=lambda *a, **kw: (status, [status], {}, {}))

    db1 = SQLiteAdapter(tmp_path / "a.sqlite", storage_context=context("first"))
    db2 = SQLiteAdapter(tmp_path / "b.sqlite", storage_context=context("second"))
    try:
        for db, expected in [(db1, "first"), (db2, "second"), (db1, "first")]:
            await db.save_strategy({"id": "fixture"})
            summary = await db.factory.get_strategy_trade_audit_summary("fixture")
            assert summary["execution_audit_gate_status"] == expected
            assert summary["execution_audit_gate_reasons"] == [expected]
    finally:
        await db1.close()
        await db2.close()


def test_aggregate_preserves_runtime_protocol_discovery(tmp_path):
    from strategy_factory.contracts.storage import MarketDataRepository, StrategyFactoryRepository

    db = SQLiteAdapter(tmp_path / "capabilities.sqlite")
    assert isinstance(db, MarketDataRepository)
    assert isinstance(db, StrategyFactoryRepository)
    assert isinstance(db.market, MarketDataRepository)
    assert not isinstance(db.market, StrategyFactoryRepository)
    assert not isinstance(db.factory, MarketDataRepository)


@pytest.mark.asyncio
async def test_execution_fill_and_incubation_replay_use_one_position_snapshot(tmp_path):
    from aiask_quant_core.storage.trade_audit_writer import record_trade_position_fill

    db = SQLiteAdapter(tmp_path / "positions.sqlite")
    fill = {
        "position_id": "p", "trade_id": "first", "account_id": "a", "strategy_id": "s",
        "order_id": "buy", "code": "600000", "fill_side": "buy", "quantity": 100,
        "price": 10, "amount": 1000, "commission": 0, "trade_time": "2026-04-01 11:00:00",
    }
    try:
        async with db.acquire() as conn, conn.transaction():
            snapshot = await record_trade_position_fill(conn, fill)
            assert snapshot["remaining_shares"] == 100
            stored = await db.factory.save_strategy_trade_position_fill(
                {**fill, "fill_id": "replay", "commission": None, "order_id": None},
            )
            assert stored["fill_id"] == "fill_first"
            assert stored["order_id"] == "buy"
            assert stored["commission"] == 0
            assert len(await db.factory.list_strategy_trade_position_fills(position_id="p")) == 1
            snapshot = await record_trade_position_fill(db.factory, {
                **fill, "trade_id": "second", "order_id": "sell", "fill_side": "sell",
                "price": 11, "amount": 1100, "trade_time": "2026-04-02 11:00:00",
            })
            assert snapshot["status"] == "closed"
            assert snapshot["remaining_shares"] == 0
            assert snapshot["net_pnl"] == 100
            assert await conn.fetchval("SELECT count(*) FROM strategy_trade_positions") == 1
        assert (await db.factory.get_strategy_trade_position("p"))["realized_pnl"] == 100
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_repository_preserves_host_with_unrelated_factory_attribute():
    class Host:
        factory = "control-plane-name"

        async def get_strategy(self, strategy_id):
            return {"id": strategy_id}

    repo = build_factory_repository(Host())
    assert await repo.get_strategy("custom") == {"id": "custom"}


def test_clearing_schema_registry_detaches_factory_for_new_adapters(tmp_path, monkeypatch):
    from aiask_quant_core.storage.sqlite import repository, schema_providers
    from strategy_factory.infrastructure.factory_schema import register_factory_schema

    monkeypatch.setattr(schema_providers, "_registry", {})
    monkeypatch.setattr(schema_providers, "_sources", {})
    monkeypatch.setattr(repository, "_provider", None)
    register_factory_schema()
    original = SQLiteAdapter(tmp_path / "old.sqlite")
    schema_providers.clear_schema_initializers()
    assert callable(original.factory.get_strategy)
    assert not hasattr(SQLiteAdapter(tmp_path / "new.sqlite"), "save_strategy")
