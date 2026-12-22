"""Interruption while a primary awaits post-processing always closes its own run."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from strategy_factory.application import factory_scheduler
from strategy_factory.application.factory_scheduler import StrategyFactoryScheduler
from strategy_factory.application.research import paper_trading_scheduler
from strategy_factory.application.scheduling import modes
from strategy_factory.application.scheduling.policy import DispatchLimits


class Store:
    def __init__(self):
        self.saved = []
        self.rows = {}
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.hook = None

    async def block(self, step):
        if self.hook == step:
            self.started.set()
            await self.release.wait()

    async def save_strategy_factory_run(self, row):
        if "run_status_marker" not in row.get("summary", {}):
            await self.block("final_write")
            if self.hook == "write_error":
                raise OSError("final write unavailable")
        self.saved.append(deepcopy(row))
        self.rows[row["run_id"]] = deepcopy(row)
        if "run_status_marker" not in row.get("summary", {}):
            await self.block("lost_ack")

    async def get_strategy_factory_run(self, key):
        return self.rows.get(key)

    async def save_strategy_factory_run_artifact(self, artifact):
        await self.block("artifact")
        return artifact


def scheduler(db, timeout):
    s = StrategyFactoryScheduler(
        db_provider=lambda: db,
        dispatch_limits=DispatchLimits(
            parallel=False,
            max_concurrency=1,
            run_timeout=timeout,
            paper_timeout=8,
        ),
    )
    s._task_board = None
    return s


@pytest.fixture
def db(monkeypatch):
    db = Store()

    async def paper(store):
        assert store is db
        await db.block("paper")
        return {"status": "ok"}

    db.paper = AsyncMock(side_effect=paper)
    monkeypatch.setattr(modes, "_gate3_record_only_enabled", lambda: False)
    monkeypatch.setattr(paper_trading_scheduler, "run_paper_trading_cycle", db.paper)
    return db


@pytest.fixture
def live_runner(db, monkeypatch):
    class Runner:
        def __init__(self, services, context):
            self.context = context

        async def run(self):
            ctx = self.context
            if ctx.read_only:
                await db.block("shadow")
            return SimpleNamespace(
                result={
                    "status": "success",
                    "run_id": ctx.run_id,
                    "trace_id": ctx.trace_id,
                    "summary": {"submitted": 1},
                    "artifacts": [{"artifact_type": "task_artifact", "payload_hash": "item"}],
                },
                persistence_failures=[],
            )

    monkeypatch.setattr(factory_scheduler, "FactoryCycleRunner", Runner)
    return db


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["paper", "shadow", "artifact", "final_write", "lost_ack"])
@pytest.mark.parametrize("stop", ["cancel", "timeout"])
async def test_primary_lifecycle_outlives_followup_artifacts_and_final_ack(live_runner, step, stop):
    db = live_runner
    db.hook = step
    owner = scheduler(db, 0.1 if stop == "timeout" else 30)
    mode = "shadow_readonly" if step == "shadow" else "legacy_primary"
    caller = asyncio.create_task(owner.run_once(execution_mode=mode))
    try:
        await asyncio.wait_for(db.started.wait(), 2)
        assert db.saved[0]["status"] == "running"
        if stop == "cancel":
            owner._run_once_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
        else:
            done, _ = await asyncio.wait({caller}, timeout=0.6)
            assert done, "outer scheduler timeout did not include result persistence"
            with pytest.raises(TimeoutError, match="run_once exceeded"):
                await caller
        assert len(db.rows) == 1
        if step == "lost_ack":
            assert len(db.saved) == 2 and db.saved[-1]["status"].startswith("success")
            assert db.saved[-1]["summary"]["submitted"] == 1
        else:
            assert [item["status"] for item in db.saved] == ["running", "interrupted"]
            assert db.saved[-1]["completed_at"]
            assert db.saved[-1]["summary"]["parity_role"] == "primary"
            assert db.saved[-1]["summary"]["reason"] == ("timeout" if stop == "timeout" else "cancelled")
    finally:
        db.release.set()
        await asyncio.gather(caller, return_exceptions=True)
        await owner.shutdown()


@pytest.mark.asyncio
async def test_missing_runtime_must_not_launch_paper_orders(db):
    owner = scheduler(db, 4)
    try:
        result = await owner.run_once(execution_mode="legacy_primary")
        assert result["summary"]["error"] == "runtime_boundary_failed"
        db.paper.assert_not_awaited()
        assert result["paper_trading_cycle"]["reason"] == "runtime_boundary_failed"
        assert [item["status"] for item in db.saved] == ["running", "failed"]
    finally:
        await owner.shutdown()


@pytest.mark.asyncio
async def test_failed_final_save_cannot_leave_running_marker(live_runner):
    db = live_runner
    db.hook = "write_error"
    owner = scheduler(db, 4)
    try:
        result = await owner.run_once(execution_mode="legacy_primary")
        assert result["summary"]["persistence_failures"]
        assert [item["status"] for item in db.saved] == ["running", "failed"]
    finally:
        await owner.shutdown()


@pytest.mark.asyncio
async def test_repeated_cancellation_waits_for_terminal_write_and_preserves_previous_cursor(live_runner):
    db = live_runner
    arrived, release = asyncio.Event(), asyncio.Event()
    save = db.save_strategy_factory_run

    async def blocking_save(row):
        if row["status"] == "interrupted":
            arrived.set()
            await release.wait()
        await save(row)

    db.save_strategy_factory_run = blocking_save
    owner = scheduler(db, 30)
    db.hook = "artifact"
    caller = asyncio.create_task(owner.run_once(execution_mode="legacy_primary"))
    try:
        await asyncio.wait_for(db.started.wait(), 2)
        owner._run_once_task.cancel()
        await asyncio.wait_for(arrived.wait(), 2)
        owner._run_once_task.cancel()
        await asyncio.sleep(0)
        assert not caller.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert [item["status"] for item in db.saved] == ["running", "interrupted"]
        assert owner.status()["cycle_count"] == 0 and owner.last_result is None
    finally:
        db.release.set()
        release.set()
        await asyncio.gather(caller, return_exceptions=True)
        await owner.shutdown()


@pytest.mark.asyncio
async def test_late_terminal_marker_cannot_overwrite_an_already_committed_run(tmp_path):
    from datetime import datetime, timezone
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema
    from strategy_factory.application.scheduling.persistence import persist_run_status_marker

    register_factory_schema()
    store = SQLiteAdapter(path=tmp_path / "late_marker.db")
    start = datetime.now(timezone.utc)
    marker = dict(
        run_id="run-1",
        trace_id="t",
        started_at=start,
        engine_version="v2",
        execution_mode="legacy_primary",
        parity_role="primary",
        read_only=False,
    )
    try:
        await store.initialize()
        await persist_run_status_marker(store, **marker, status="running")
        await store.save_strategy_factory_run({**marker, "status": "success", "summary": {"submitted": 9}})
        await persist_run_status_marker(store, **marker, status="interrupted", completed_at=start)
        row = await store.get_strategy_factory_run(marker["run_id"])
        assert row["status"] == "success" and row["summary"]["submitted"] == 9
        await persist_run_status_marker(store, **marker, status="running")
        assert (await store.get_strategy_factory_run(marker["run_id"]))["status"] == "success"
        pending = {**marker, "run_id": "run-2"}
        await persist_run_status_marker(store, **pending, status="running")
        await persist_run_status_marker(store, **pending, status="interrupted", completed_at=start)
        assert (await store.get_strategy_factory_run("run-2"))["status"] == "interrupted"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_cancellation_of_one_parallel_request_does_not_close_another_primary(monkeypatch, db):
    both = asyncio.Event()
    parked = asyncio.Event()
    seen = {}

    class Runner:
        def __init__(self, services, context):
            self.context = context

        async def run(self):
            code = self.context.target_codes[0]
            seen[code] = self.context.run_id
            if len(seen) == 2:
                both.set()
            await both.wait()
            if code == "000001":
                await parked.wait()
            result = {"status": "success", "summary": {"submitted": 1}, "run_id": self.context.run_id}
            return SimpleNamespace(result=result, persistence_failures=[])

    monkeypatch.setattr(factory_scheduler, "FactoryCycleRunner", Runner)
    owner = StrategyFactoryScheduler(
        db_provider=lambda: db, dispatch_limits=DispatchLimits(parallel=True, max_concurrency=2, run_timeout=3)
    )
    owner._task_board = None

    async def dispatch(code):
        return await owner._perform_run(
            db,
            execution_mode=modes.FactoryExecutionMode.LEGACY_PRIMARY,
            dispatch_id=code,
            target_codes=[code],
            parallel=True,
        )

    left = asyncio.create_task(dispatch("000001"))
    right = asyncio.create_task(dispatch("600000"))
    try:
        await asyncio.wait_for(both.wait(), 2)
        left.cancel()
        with pytest.raises(asyncio.CancelledError):
            await left
        await right
        assert db.rows[seen["000001"]]["status"] == "interrupted"
        assert db.rows[seen["600000"]]["status"].startswith("success")
        assert len(db.saved) == 4 and owner.status()["cycle_count"] == 0
    finally:
        parked.set()
        await asyncio.gather(left, right, return_exceptions=True)
        await owner.shutdown()
