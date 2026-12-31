"""Exercise real standalone claims after both processes read the same queue row."""

import asyncio
import multiprocessing
from contextlib import asynccontextmanager

import pytest
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.cli.run_strategy_factory import StrategyFactoryRunner
from strategy_factory.infrastructure.factory_schema import register_factory_schema


async def _compete(path, barrier, result, name):
    register_factory_schema()
    db = SQLiteAdapter(path=path)
    await db.initialize()
    try:

        class SynchronizedQueue:
            async def list_strategy_factory_dispatches(self, **kwargs):
                rows = await db.list_strategy_factory_dispatches(**kwargs)
                assert [row["dispatch_id"] for row in rows] == ["race"]
                barrier.wait(timeout=30)
                return rows

            async def update_strategy_factory_dispatch(self, **kwargs):
                return await db.update_strategy_factory_dispatch(**kwargs)

        runner = StrategyFactoryRunner()
        claim = await runner._claim_queued_dispatch({"db_provider": SynchronizedQueue})
        if claim is None:
            assert getattr(runner, "_active_dispatch", None) is None
            await runner._mark_active_dispatch_failed(RuntimeError("lost"))
            result.put((name, False))
        else:
            assert claim["metadata"]["runner"] == "standalone"
            assert claim["dispatch_id"] == "race"
            stored = await db.update_strategy_factory_dispatch(
                "race", expected_status="running", status="completed", run_id=name
            )
            assert stored["run_id"] == name
            result.put((name, True))
    finally:
        await db.close()


def _worker(*args):
    asyncio.run(_compete(*args))


def _ledger_worker(path, barrier, result, worker_id, run_id, reached_write):
    async def compete():
        register_factory_schema()
        db = SQLiteAdapter(path=path)
        await db.initialize()
        repository = db.factory
        acquire = repository.acquire
        try:
            @asynccontextmanager
            async def synchronized_acquire():
                async with acquire() as conn:
                    fetchrow = conn.fetchrow

                    async def synchronized_fetchrow(sql, *args):
                        if "INSERT INTO factory_run_locks" in sql:
                            reached_write.put(worker_id)
                            barrier.wait(timeout=30)
                        return await fetchrow(sql, *args)

                    conn.fetchrow = synchronized_fetchrow
                    try:
                        yield conn
                    finally:
                        conn.fetchrow = fetchrow

            repository.acquire = synchronized_acquire
            claim = await db.claim_factory_run(run_id, owner_id=worker_id)
            result.put((worker_id, bool(claim)))
        finally:
            await db.close()

    asyncio.run(compete())


@pytest.mark.asyncio
async def test_standalone_process_claim_race(tmp_path):
    path = tmp_path / "race.db"
    db = SQLiteAdapter(path=path)
    await db.initialize()
    try:
        await db.create_strategy_factory_dispatch(
            dict(dispatch_id="race", status="queued", metadata={"runner": "external"})
        )
    finally:
        await db.close()
    ctx = multiprocessing.get_context("spawn")
    result = ctx.Queue()
    barrier = ctx.Barrier(2)
    workers = []
    try:
        for name in ("first", "second"):
            child = ctx.Process(target=_worker, args=(path, barrier, result, name))
            child.start()
            workers.append(child)
        for child in workers:
            child.join(50)
            assert child.exitcode == 0
        outcomes = dict(result.get(timeout=5) for _ in workers)
        assert set(outcomes) == {"first", "second"} and sum(outcomes.values()) == 1
        winner = next(key for key, won in outcomes.items() if won)
    finally:
        for child in workers:
            if child.is_alive():
                child.terminate()
                child.join()
        result.close()
    db = SQLiteAdapter(path=path)
    await db.initialize()
    try:
        assert (
            await db.update_strategy_factory_dispatch(
                "race", expected_status="running", status="failed", error="late"
            )
            is None
        )
        row = await db.get_strategy_factory_dispatch("race")
        assert (
            row["status"] == "completed"
            and row["run_id"] == winner
            and not row["error"]
        )
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_paused_claim_rolls_back_entire_receipt(tmp_path):
    from strategy_factory.contracts.release_pause import pause

    path = tmp_path / "paused.db"
    db = SQLiteAdapter(path=path)
    await db.initialize()
    try:
        await db.create_strategy_factory_dispatch(
            dict(dispatch_id="paused", status="queued", metadata={"runner": "external"})
        )
        before = await db.get_strategy_factory_dispatch("paused")
        await pause(db, "test")
        with pytest.raises(RuntimeError, match="release_paused"):
            await StrategyFactoryRunner()._claim_queued_dispatch(
                {"db_provider": lambda: db}
            )
    finally:
        await db.close()
    reopened = SQLiteAdapter(path=path)
    await reopened.initialize()
    try:
        assert await reopened.get_strategy_factory_dispatch("paused") == before
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_factory_control_claim_serializes_competing_writers(tmp_path):
    path = tmp_path / "ledger-race.db"
    db = SQLiteAdapter(path=path)
    await db.initialize()
    workers = []
    ctx = multiprocessing.get_context("spawn")
    result = ctx.Queue()
    reached_write = ctx.Queue()
    barrier = ctx.Barrier(2)
    try:
        run = await db.request_factory_run(
            {"factory": "strategy_factory", "idempotency_key": "concurrent-ledger"}
        )
        for worker_id in ("first", "second"):
            child = ctx.Process(
                target=_ledger_worker,
                args=(path, barrier, result, worker_id, run["run_id"], reached_write),
            )
            child.start()
            workers.append(child)
        assert {reached_write.get(timeout=35) for _ in workers} == {"first", "second"}
        for child in workers:
            child.join(45)
            assert child.exitcode == 0
        outcomes = dict(result.get(timeout=5) for _ in workers)
        assert set(outcomes) == {"first", "second"} and sum(outcomes.values()) == 1
        winner = next(worker_id for worker_id, won in outcomes.items() if won)
        row = await db.get_factory_run(run["run_id"])
        assert (row["status"], row["owner_id"], row["attempt_count"]) == ("running", winner, 1)
        async with db.acquire() as conn:
            assert await conn.fetch("SELECT run_id, owner_id FROM factory_run_locks") == [
                {"run_id": run["run_id"], "owner_id": winner},
            ]
    finally:
        for child in workers:
            if child.is_alive():
                child.terminate()
                child.join()
        result.close()
        reached_write.close()
        await db.close()
