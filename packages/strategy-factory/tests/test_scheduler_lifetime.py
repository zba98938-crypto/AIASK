"""Prove that scheduler work cannot outlive the repository it borrows."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from strategy_factory.application.factory_scheduler import StrategyFactoryScheduler
from strategy_factory.application.scheduling.policy import DispatchLimits
from strategy_factory.contracts.dependencies import RuntimeDependencies, RuntimeProviders


class OwnedStore:
    def __init__(self):
        self.events = []
        self.rows = {}
        self.closed = False
        self.unexpected_io = []

    def record(self, label):
        if self.closed:
            self.unexpected_io.append(label)
        self.events.append(label)

    async def close(self):
        self.record("close")
        self.closed = True

    async def create_strategy_factory_dispatch(self, payload):
        self.record("create")
        self.rows[payload["dispatch_id"]] = dict(payload)
        return dict(payload)

    async def update_strategy_factory_dispatch(self, key, **kwargs):
        self.record(kwargs["status"])
        self.rows[key].update(kwargs)
        return dict(self.rows[key])

    async def save_scheduler_state(self, payload):
        self.record("saved-state")

    async def get_strategy_factory_dispatch(self, key):
        self.record("read")
        return dict(self.rows[key])


def host(*, parallel=False, timeout=2):
    repository = OwnedStore()
    dependencies = RuntimeDependencies(
        providers=RuntimeProviders(),
        db_provider=lambda: repository,
        adapters=SimpleNamespace(),
        close_callbacks=(repository.close,),
    )
    scheduler = StrategyFactoryScheduler(
        dependencies=dependencies,
        dispatch_limits=DispatchLimits(parallel=parallel, max_concurrency=2, run_timeout=timeout),
    )
    scheduler._task_board = None
    scheduler._persist_run_result = AsyncMock()
    return scheduler, repository


def outcome(run_id="r", status="success"):
    return {"run_id": run_id, "status": status, "summary": {}, "artifact_refs": []}, []


@pytest.mark.asyncio
async def test_shutdown_waits_for_shielded_work_even_after_its_only_waiter_is_cancelled():
    scheduler, db = host()
    started, release = asyncio.Event(), asyncio.Event()

    async def execute(store, **kwargs):
        started.set()
        await release.wait()
        store.record("finish")
        return outcome()

    scheduler._execute_factory_run_once_mode = execute
    caller = asyncio.create_task(scheduler.run_once())
    await started.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    first = asyncio.create_task(scheduler.shutdown())
    second = asyncio.create_task(scheduler.shutdown())
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert not db.closed
    release.set()
    await asyncio.wait_for(second, timeout=2)
    await scheduler.shutdown()
    assert db.events == ["finish", "saved-state", "close"]
    assert scheduler._run_once_task is None and db.unexpected_io == []
    with pytest.raises(RuntimeError, match="closed"):
        await scheduler.run_once()
    with pytest.raises(RuntimeError, match="closed"):
        await scheduler.dispatch_run()
    with pytest.raises(RuntimeError, match="closed"):
        scheduler.start()


@pytest.mark.asyncio
@pytest.mark.parametrize("parallel", [False, True])
async def test_shutdown_cancels_queue_and_joins_running_database_finalizers_before_close(monkeypatch, parallel):
    monkeypatch.setenv("STRATEGY_FACTORY_SHUTDOWN_GRACE_SEC", "0")
    monkeypatch.setenv("STRATEGY_FACTORY_SHUTDOWN_CANCEL_TIMEOUT_SEC", "0.001")
    scheduler, db = host(parallel=parallel)
    expected = 2 if parallel else 1
    started, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    executing = []

    async def execute(store, *, target_codes, **kwargs):
        executing.append(target_codes)
        if len(executing) == expected:
            started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
            await release.wait()
            store.record("finalizer")

    scheduler._execute_factory_run_once_mode = execute
    accepted = [await scheduler.dispatch_run(target_codes=[f"{600000 + i}"]) for i in range(expected + 2)]
    await asyncio.wait_for(started.wait(), timeout=2)
    close = asyncio.create_task(scheduler.shutdown())
    await asyncio.wait_for(cancelled.wait(), timeout=2)
    await asyncio.sleep(0.005)
    assert not db.closed
    release.set()
    await asyncio.wait_for(close, timeout=2)
    assert len(executing) == expected
    assert db.events.count("finalizer") == expected
    assert db.events[-1:] == ["close"] and db.unexpected_io == []
    assert not scheduler._dispatch_tasks
    for entry in accepted:
        row = db.rows[entry["dispatch_id"]]
        assert row["status"] == "failed" and row["error"] == "cancelled"
        assert row["metadata"]["error_type"] == "CancelledError"


@pytest.mark.asyncio
async def test_shutdown_in_admission_does_not_publish_an_orphan_worker():
    scheduler, db = host()
    started, release = asyncio.Event(), asyncio.Event()
    publish = db.create_strategy_factory_dispatch

    async def slow(payload):
        result = await publish(payload)
        started.set()
        await release.wait()
        return result

    db.create_strategy_factory_dispatch = slow
    caller = asyncio.create_task(scheduler.dispatch_run())
    await started.wait()
    shutdown = asyncio.create_task(scheduler.shutdown())
    await asyncio.sleep(0)
    assert not db.closed
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
    await shutdown
    assert not scheduler._dispatch_tasks
    assert db.events == ["create", "failed", "close"]
    assert next(iter(db.rows.values()))["error"] == "cancelled"


@pytest.mark.asyncio
async def test_shutdown_immediately_after_enqueue_does_not_leave_ready_rows_or_start_work():
    scheduler, db = host()
    scheduler._execute_factory_run_once_mode = AsyncMock(return_value=outcome())
    accepted = await scheduler.dispatch_run()
    await scheduler.shutdown()
    scheduler._execute_factory_run_once_mode.assert_not_called()
    assert db.rows[accepted["dispatch_id"]]["status"] == "failed"
    assert db.events[-1] == "close" and db.unexpected_io == []


@pytest.mark.asyncio
async def test_stop_and_shutdown_join_a_retiring_timer_and_do_not_admit_new_dispatches():
    scheduler, db = host()
    arrived, release = asyncio.Event(), asyncio.Event()

    async def sleep(_seconds):
        arrived.set()
        try:
            await asyncio.Event().wait()
        finally:
            await release.wait()
            db.record("timer-finished")

    scheduler._timer.sleep = sleep
    scheduler.start()
    scheduler.start()
    await arrived.wait()
    scheduler.stop()
    close = asyncio.create_task(scheduler.shutdown())
    await asyncio.sleep(0)
    assert not db.closed
    release.set()
    await close
    assert db.events == ["timer-finished", "close"]
    assert scheduler._task is None and not scheduler._retiring


@pytest.mark.asyncio
async def test_same_request_can_join_but_distinct_target_lists_are_not_dropped():
    scheduler, db = host()
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def execute(store, *, target_codes, **kwargs):
        calls.append(target_codes)
        started.set()
        await release.wait()
        return outcome(target_codes[0])

    scheduler._execute_factory_run_once_mode = execute
    left = asyncio.create_task(scheduler.run_once(target_codes=["600000"]))
    await started.wait()
    same = asyncio.create_task(scheduler.run_once(target_codes=["600000"]))
    right = asyncio.create_task(scheduler.run_once(target_codes=["000001"]))
    await asyncio.sleep(0)
    assert calls == [["600000"]]
    release.set()
    results = await asyncio.gather(left, same, right)
    assert [r["run_id"] for r in results] == ["600000", "600000", "000001"]
    assert calls == [["600000"], ["000001"]]
    assert scheduler.status()["cycle_count"] == 2
    await scheduler.shutdown()
    assert db.unexpected_io == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome_status,dispatch_status",
    [
        ("partial_llm", "partial"),
        ("partial_infra", "partial"),
        ("success_observe_only", "success"),
        ("failed", "failed"),
        ("skipped", "skipped"),
        ("garbage", "failed"),
    ],
)
async def test_dispatch_retains_raw_subtype_and_never_maps_a_partial_or_invalid_status_to_success(
    outcome_status, dispatch_status
):
    scheduler, db = host()
    scheduler._execute_factory_run_once_mode = AsyncMock(return_value=outcome(status=outcome_status))
    accepted = await scheduler.dispatch_run()
    key = accepted["dispatch_id"]
    await scheduler._dispatch_tasks[key]
    row = await scheduler.get_dispatch_status(key)
    assert row["status"] == dispatch_status
    assert row["metadata"]["result_status"] == outcome_status
    assert row["metadata"]["degraded"] is (dispatch_status == "partial")
    await scheduler.shutdown()
    assert db.unexpected_io == []


@pytest.mark.asyncio
async def test_shutdown_waits_for_inflight_status_reader_and_rejects_future_repository_reads():
    scheduler, db = host()
    arrived, release = asyncio.Event(), asyncio.Event()

    async def read(key):
        arrived.set()
        await release.wait()
        db.record("read-done")
        return {"dispatch_id": key}

    db.get_strategy_factory_dispatch = read
    reader = asyncio.create_task(scheduler.get_dispatch_status("probe"))
    await arrived.wait()
    closing = asyncio.create_task(scheduler.shutdown())
    for _ in range(6):
        await asyncio.sleep(0)
    release.set()
    assert (await reader)["dispatch_id"] == "probe"
    await closing
    assert db.events == ["read-done", "close"] and db.unexpected_io == []
    with pytest.raises(RuntimeError, match="closed"):
        await scheduler.get_dispatch_status("probe")


@pytest.mark.asyncio
@pytest.mark.parametrize("parallel", [False, True])
async def test_standalone_shadow_dispatch_keeps_status_in_memory_without_database_io(parallel):
    scheduler, db = host(parallel=parallel)
    arrived, release = asyncio.Event(), asyncio.Event()

    async def execute(store, **kwargs):
        assert store is db
        arrived.set()
        await release.wait()
        return outcome(status="success_observe_only")

    scheduler._execute_factory_run_once_mode = execute
    try:
        accepted = await scheduler.dispatch_run(execution_mode="stock_first_observe_shadow", target_codes=["600000"])
        key = accepted["dispatch_id"]
        worker = scheduler._dispatch_tasks[key]
        await arrived.wait()
        running = await scheduler.get_dispatch_status(key)
        assert running["status"] == "running" and running["background_task_active"]
        running["metadata"]["target_codes"].clear()
        release.set()
        await worker
        row = await scheduler.get_dispatch_status(key)
        assert row["metadata"]["target_codes"] == ["600000"]
        assert row["status"] == "success" and row["metadata"]["result_status"] == "success_observe_only"
        assert accepted["status"] == "queued"
        assert not db.rows and not db.events
        scheduler._persist_run_result.assert_not_called()
    finally:
        release.set()
        await scheduler.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["run_once", "dispatch_run", "get_dispatch_status"])
async def test_bound_scheduler_rejects_another_database_before_any_io(entry):
    scheduler, first = host()
    second = OwnedStore()
    first.load_scheduler_state = AsyncMock(return_value={"cycle_count": 10})
    second.load_scheduler_state = AsyncMock(return_value={"cycle_count": 300})
    scheduler._execute_factory_run_once_mode = AsyncMock(return_value=outcome())
    try:
        with pytest.raises(ValueError, match="database"):
            if entry == "get_dispatch_status":
                await scheduler.get_dispatch_status("other", db=second)
            else:
                await getattr(scheduler, entry)(db=second)
        assert not (first.events or second.events)
        first.load_scheduler_state.assert_not_awaited()
        second.load_scheduler_state.assert_not_awaited()
        await scheduler.run_once(db=first)
        assert scheduler.status()["cycle_count"] == 11
        with pytest.raises(ValueError, match="database"):
            await scheduler.run_once(db=second)
        assert not second.events
        assert scheduler.status()["cycle_count"] == 11
    finally:
        await scheduler.shutdown()


@pytest.mark.asyncio
async def test_scheduler_without_a_provider_captures_explicit_database_before_first_await():
    scheduler = StrategyFactoryScheduler()
    scheduler._task_board = None
    a, b = OwnedStore(), OwnedStore()
    a.load_scheduler_state = AsyncMock(return_value={"cycle_count": 10})
    b.load_scheduler_state = AsyncMock(return_value={"cycle_count": 300})
    scheduler._execute_factory_run_once_mode = AsyncMock(return_value=outcome())
    try:
        await scheduler.run_once(db=a)
        with pytest.raises(ValueError, match="database"):
            await scheduler.run_once(db=b)
        b.load_scheduler_state.assert_not_awaited()
        assert scheduler.status()["cycle_count"] == 11 and not b.events
        await scheduler.run_once()
        assert scheduler.status()["cycle_count"] == 12
    finally:
        await scheduler.shutdown()
