"""Exercise the public repository contract through the SQLite and facade entry points."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date

import pytest

from aiask_quant_core.storage import SQLiteAdapter
from strategy_factory.api import StrategyFactoryRepository
from strategy_factory.api.runtime import FactoryRepository, FactoryRepositoryError
from strategy_factory.contracts.storage import REQUIRED_REPOSITORY_METHODS


@asynccontextmanager
async def database(tmp_path):
    db = SQLiteAdapter(tmp_path / "contracts.sqlite3")
    try:
        yield db
    finally:
        await db.close()


def test_public_protocol_keeps_dispatch_read_without_requiring_scheduler_extensions():
    scheduler = {"save_scheduler_state", "load_scheduler_state", "reclaim_stale_strategy_task_runs"}

    async def method(self, *args, **kwargs):
        return []

    # A host implementing the original public protocol need not host the scheduler.
    methods = set(REQUIRED_REPOSITORY_METHODS).difference(scheduler)
    methods.add("list_strategy_factory_dispatches")
    legacy = type("LegacyHost", (), dict.fromkeys(methods, method))()
    assert isinstance(legacy, StrategyFactoryRepository)
    assert set(FactoryRepository(legacy).missing_capabilities()) == scheduler


@pytest.mark.asyncio
async def test_dispatch_listing_is_forwardable_but_not_required_for_every_host(tmp_path):
    async with database(tmp_path) as db:
        repo = FactoryRepository(db)
        assert repo.supports("list_strategy_factory_dispatches")
        await repo.create_strategy_factory_dispatch(payload={"dispatch_id": "d"})
        assert [row["dispatch_id"] for row in await repo.list_strategy_factory_dispatches(status="queued")] == ["d"]
        assert await repo.call("list_strategy_factory_dispatches", status="completed") == []
        assert not repo.supports("get_klines")
        assert not repo.supports("acquire")
        with pytest.raises(FactoryRepositoryError):
            await repo.call("acquire")

    class LegacyHost:
        async def get_klines(self, code, limit=500):
            return []

    repo = FactoryRepository(LegacyHost())
    assert not repo.supports("get_klines")
    assert "list_strategy_factory_dispatches" not in repo.missing_capabilities()
    assert await repo.try_call("list_strategy_factory_dispatches", default=[]) == []


@pytest.mark.asyncio
async def test_factor_horizon_and_storage_period_are_both_accepted(tmp_path):
    async with database(tmp_path) as db:
        await db.save_factor_ic("f", "5", date(2026, 6, 1), 0.0)
        history = await db.market.get_factor_ic_history(factor_name="f", horizon="5", limit=1)
        assert history[0]["ic_value"] == 0.0
        assert await db.get_factor_ic_history("f", period="5") == history
        with pytest.raises(TypeError, match="period"):
            await db.get_factor_ic_history("f", period="5", horizon="20")


@pytest.mark.asyncio
async def test_market_positionally_supplied_limit_and_storage_dates_both_work(tmp_path):
    async with database(tmp_path) as db:
        async with db.acquire() as conn:
            await conn.executemany(
                "INSERT INTO kline_1d (time,code,open,high,low,close,volume) VALUES ($1, '600519',10,11,9,$2,10000)",
                [("2026-06-01T15:00:00+08:00", 10), ("2026-06-02T15:00:00+08:00", 11)],
            )
        assert [row["close"] for row in await db.market.get_klines("600519", 1)] == [11]
        assert [row["close"] for row in await db.get_klines("600519", "2026-06-01", "2026-06-01")] == [10]


@pytest.mark.asyncio
async def test_snapshot_lineage_metrics_and_elimination_accept_public_keywords(tmp_path):
    async with database(tmp_path) as db:
        repo = FactoryRepository(db)
        await repo.call("save_strategy", {"id": "s"})
        day = date(2026, 6, 1)
        await repo.save_daily_snapshot(snapshot_date=day, snapshot={"fear_greed_index": 7})
        assert (await db.get_daily_snapshot(day))["fear_greed_index"] == 7
        await db.factory.save_strategy_lineage(strategy_id="s", parent_strategy_id=None, reason="new", snapshot={"r": 0})
        assert await db.fetchval("SELECT spawn_reason FROM strategy_lineage WHERE strategy_id='s'") == "new"
        await db.save_strategy_metrics(strategy_id="s", period="test", payload={"trade_count": 0})
        assert (await repo.get_strategy_metrics("s"))[0]["trade_count"] == 0
        await repo.save_strategy_metrics(strategy_id="s", period="test", metrics={"trade_count": 5})
        assert (await repo.get_strategy_metrics("s"))[0]["trade_count"] == 5
        await repo.save_elimination_log(strategy_id="s", log_date=day, red_flags=[], reason="sample")
        assert await db.fetchval("SELECT reason FROM strategy_elimination_log WHERE strategy_id='s'") == "sample"


@pytest.mark.asyncio
async def test_evidence_keys_survive_public_keyword_writes(tmp_path):
    async with database(tmp_path) as db:
        repo = FactoryRepository(db)
        task = await repo.save_factory_task_evidence(payload={"task_key": "task", "evidence_type": "headline"})
        candidate = await repo.save_strategy_candidate_evidence(payload={"candidate_id": "c", "evidence_id": "ev"})
        signal = await repo.save_strategy_signal_evidence(payload={"signal_id": "sig", "evidence_id": "ev"})
        assert (task["task_key"], candidate["candidate_id"], signal["signal_id"]) == ("task", "c", "sig")


@pytest.mark.asyncio
async def test_task_and_factory_updates_accept_public_keywords(tmp_path):
    async with database(tmp_path) as db:
        repo = FactoryRepository(db)
        experiment = await repo.save_strategy_generation_experiment(payload={"experiment_id": "x"})
        assert experiment["experiment_id"] == "x"
        task = await repo.save_strategy_task_run(payload={"task_name": "fixture"})
        completed = await repo.update_strategy_task_run(task_run_id=task["id"], status="done")
        assert completed["status"] == "done"
        theme = await repo.save_factory_theme_definition(payload={"theme_code": "sample"})
        assert theme["theme_code"] == "sample"
        await repo.save_strategy_factory_run(results={"run_id": "run", "status": "ok"})
        assert (await repo.get_strategy_factory_run("run"))["status"] == "ok"
