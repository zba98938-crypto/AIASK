import asyncio
import pytest
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.contracts.run_context import factory_run_scope, status_metadata


@pytest.mark.asyncio
async def test_concurrent_scopes_reset():
    async def worker(key):
        with factory_run_scope(key):
            await asyncio.sleep(0)
            with pytest.raises(RuntimeError), factory_run_scope("nested"):
                raise RuntimeError()
            assert status_metadata({}) == {"factory_run_id": key}
        assert status_metadata(None) == {}

    await asyncio.gather(worker("first"), worker("second"))


@pytest.mark.asyncio
async def test_sqlite_status_run_binding(tmp_path):
    db = SQLiteAdapter(path=tmp_path / "synthetic.db")
    await db.initialize()
    try:
        await db.save_strategy(dict(id="s", status="incubating"))
        supplied = {"task_run_id": "task", "details": "x" * 2000000}
        with factory_run_scope("cycle"):
            with pytest.raises(ValueError, match="factory_run_id_conflict"):
                await db.update_strategy_status(
                    "s", "rejected", metadata={"factory_run_id": "other"}
                )
            await db.update_strategy_status("s", "rejected", metadata=supplied)
        assert "factory_run_id" not in supplied
        rows = await db.list_strategy_status_events("s")
        assert len(rows) == 1 and rows[0]["from_status"] == "incubating"
        assert rows[0]["metadata"]["factory_run_id"] == "cycle"
        await db.update_strategy_status("s", "draft")
        assert any(
            r["to_status"] == "draft" and "factory_run_id" not in r["metadata"]
            for r in await db.list_strategy_status_events("s")
        )
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_detached_submission_initial_event(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from strategy_factory.application.submission.persistence import (
        StrategyUpsertService,
    )

    db = SQLiteAdapter(path=tmp_path / "submission.db")
    await db.initialize()
    try:

        async def call(method, data):
            return await getattr(db, method)(data)

        async def update(conn, *args, **kwargs):
            await conn.update_strategy_status(*args, **kwargs)

        service = StrategyUpsertService(update_status=update)
        service._persist_trade_prediction = AsyncMock()
        service.persist_metrics = AsyncMock()

        async def submit(key):
            await service.persist_candidate(
                strategy_id="s",
                candidate={"factory_run_id": key},
                data={"id": "s"},
                metrics={},
                validation_report=None,
                risk_report=None,
                gate={},
                repository=SimpleNamespace(connection=db, call=call),
                refresh_existing=False,
                read_only=False,
            )

        with factory_run_scope("other"):
            with pytest.raises(ValueError, match="factory_run_id_conflict"):
                await submit("cycle")
        assert await db.get_strategy("s") is None
        await submit("cycle")
        await submit("cycle")
        rows = await db.list_strategy_status_events("s")
        assert len(rows) == 1 and rows[0]["to_status"] == "submitted"
        assert rows[0]["metadata"]["factory_run_id"] == "cycle"
        await db.update_strategy_status("s", "rejected")
        await submit("second")
        rows = await db.list_strategy_status_events("s")
        assert len(rows) == 3
        assert any(
            row["from_status"] == "rejected"
            and row["metadata"]["factory_run_id"] == "second"
            for row in rows
        )
    finally:
        await db.close()


async def _submit_in_worker(path, candidate):
    from strategy_factory.application.submission.persistence import (
        StrategyUpsertService,
    )
    from strategy_factory.infrastructure.factory_repository import FactoryRepository

    from strategy_factory.infrastructure.factory_schema import register_factory_schema

    register_factory_schema()
    db = SQLiteAdapter(path=path)
    await db.initialize()
    try:
        await StrategyUpsertService().persist_candidate(
            strategy_id="worker-s",
            candidate=candidate,
            data={"id": "worker-s"},
            metrics={},
            validation_report=None,
            risk_report=None,
            gate={},
            repository=FactoryRepository(db),
            refresh_existing=False,
            read_only=False,
        )
    finally:
        await db.close()


def _worker(path, payload):
    import json

    asyncio.run(_submit_in_worker(path, json.loads(payload)))


def test_spawned_worker_replay(tmp_path):
    import multiprocessing
    import json
    from strategy_factory.cli.compare_replay import read_ledgers

    path = tmp_path / "worker.db"
    for _ in range(2):
        child = multiprocessing.get_context("spawn").Process(
            target=_worker, args=(path, json.dumps({"factory_run_id": "worker-run"}))
        )
        child.start()
        child.join(45)
        if child.is_alive():
            child.terminate()
            child.join()
            pytest.fail("child timed out")
        assert child.exitcode == 0
    day = "2026-01-05"
    events = read_ledgers(path, {day}, run_days={"worker-run": day})["states"]
    assert len(events) == 1
    assert events[0]["day"] == day
    assert events[0]["value"]["metadata"]["factory_run_id"] == "worker-run"


@pytest.mark.asyncio
async def test_internal_type_error_never_retries_without_metadata():
    from strategy_factory.domain.targets import _update_strategy_status

    calls = []

    class Writer:
        async def update_strategy_status(self, sid, status, **kwargs):
            calls.append(kwargs)
            raise TypeError("write failed")

    with pytest.raises(TypeError, match="write failed"):
        await _update_strategy_status(
            Writer(), "s", "submitted", metadata={"factory_run_id": "run"}
        )
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_legacy_writer_cannot_drop_run_id():
    from strategy_factory.domain.targets import _update_strategy_status

    calls = []

    class Legacy:
        async def update_strategy_status(self, sid, status):
            calls.append((sid, status))

    writer = Legacy()
    with pytest.raises(TypeError):
        await _update_strategy_status(
            writer, "s", "submitted", metadata={"factory_run_id": "cycle"}
        )
    assert not calls
    await _update_strategy_status(writer, "s", "draft", reason="legacy")
    assert calls == [("s", "draft")]
