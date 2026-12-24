"""Scheduling decisions use local dates, explicit limits and durable checkpoints."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

TZ = timezone(timedelta(hours=8))


def local(hour, minute=0, day=21):
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


def test_policy_observes_calendar_trading_period_boundaries_and_completion_intervals():
    from strategy_factory.application.scheduling.policy import SchedulingPolicy

    calendar = SimpleNamespace(is_trading_day=lambda day: day == date(2026, 12, 21) or day == date(2026, 12, 24))
    policy = SchedulingPolicy(
        calendar=calendar,
        timezone=TZ,
        startup_delay=9,
        market_interval=300,
        off_hours_interval=600,
        non_trading_interval=3600,
        adaptive=True,
        matrix_enabled=True,
        matrix_window="market_hours",
    )
    assert policy.next_wait(local(10), cycle_count=0, recent_submissions=None) == 9
    assert policy.next_wait(local(9, 29), cycle_count=1, recent_submissions=None) == 600
    assert policy.next_wait(local(9, 30), cycle_count=1, recent_submissions=None) == 300
    assert policy.next_wait(local(14, 59), cycle_count=1, recent_submissions=0) == 450
    assert policy.next_wait(local(14, 59), cycle_count=1, recent_submissions=9) == 225
    assert policy.next_wait(local(15), cycle_count=1, recent_submissions=9) == 600
    assert policy.next_wait(local(11, day=22), cycle_count=1, recent_submissions=9) == 3600
    assert policy.bulk_window(local(14, 59))["run_window_active"] is True
    assert policy.bulk_window(local(15))["skip_reason"] == "outside_run_window"
    assert policy.bulk_window(local(11, day=26))["current_period"] == "off_hours"


def test_daily_policy_skips_holidays_and_uses_configured_timezone():
    from strategy_factory.application.scheduling.policy import SchedulingPolicy

    calendar = SimpleNamespace(is_trading_day=lambda d: d.day in (21, 24))
    policy = SchedulingPolicy(calendar=calendar, timezone=TZ, mode="daily", run_time=time(19))
    assert policy.next_wait(local(18, 55), cycle_count=2, recent_submissions=0) == 300
    assert policy.next_wait(local(19), cycle_count=2, recent_submissions=0) == 3 * 86400
    assert policy.next_wait(local(19, 5), cycle_count=2, recent_submissions=0) == 3 * 86400 - 300
    assert policy.next_wait(local(18, 55).astimezone(timezone.utc), cycle_count=2, recent_submissions=0) == 300


def test_backpressure_clamps_config_and_keeps_local_bulk_tasks_on_a_separate_budget():
    from strategy_factory.application.scheduling.policy import ResearchLimits, ProviderCapacity

    limits = ResearchLimits(
        concurrency=5,
        bulk_concurrency=10,
        task_timeout=180,
        external_timeout=120,
        bulk_timeout=360,
        fallback_timeout=10,
    )
    remote = ProviderCapacity(enabled=True, concurrency=3, bulk_external=True)
    local_bulk = ProviderCapacity(enabled=True, concurrency=3, bulk_external=False)
    assert limits.lanes(remote, has_bulk_tasks=True) == (3, 3)
    assert limits.lanes(local_bulk, has_bulk_tasks=True) == (3, 10)
    assert limits.lanes(local_bulk, has_bulk_tasks=False) == (3, 3)
    assert limits.timeout(remote, {}) == 120
    assert limits.timeout(remote, {"disable_external_llm": True}) == 180
    assert limits.timeout(remote, {"task_source": "bulk_stock_matrix"}) == 360
    assert limits.timeout(remote, {"task_source": "matrix"}, local_fallback=True) == 10
    assert limits.timeout(local_bulk, {"task_source": "bulk_stock_matrix"}) == 360
    assert limits.timeout(ProviderCapacity(), {}) == 180


@pytest.mark.asyncio
async def test_restart_recovers_a_committed_cursor_and_budget_even_after_an_incomplete_latest_run(tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema
    from strategy_factory.application.scheduling.state import SchedulerState

    register_factory_schema()
    path = tmp_path / "scheduling.sqlite3"
    db = SQLiteAdapter(path=path)
    await db.initialize()
    try:
        state = SchedulerState()
        await state.restore(db, now=local(10))
        state.daily_run_count = 4
        state.consecutive_failures = 2
        state.circuit_state = "open"
        state.circuit_open_until = local(11)
        result = {
            "run_id": "run-1",
            "status": "success",
            "summary": {
                "bulk_stock_matrix_enabled": True,
                "bulk_stock_matrix_next_task_offset": 58,
                "bulk_stock_matrix_next_universe_offset": 121,
                "incubation_budget_family_counts": {"trend": 0, "carry": 3},
                "scan_research_task_budget": 6,
                "selected_bulk_task_count": 0,
            },
        }
        state.record_cycle(result)
        assert await state.persist(db)
        await db.save_strategy_factory_run(
            {
                "run_id": "incomplete",
                "status": "running",
                "started_at": local(10, 1).isoformat(),
                "summary": {},
                "stages": {},
            }
        )
    finally:
        await db.close()
    fresh_db = SQLiteAdapter(path=path)
    await fresh_db.initialize()
    try:
        fresh = SchedulerState()
        await fresh.restore(fresh_db, now=local(10, 5))
        assert fresh.cycle_count == 1 and fresh.daily_run_count == 4
        assert fresh.circuit_state == "open" and fresh.circuit_open_until == local(11)
        assert fresh.consecutive_failures == 2
        assert fresh.recent_submissions == 3
        assert fresh.budget["scan_research_task_budget"] == 6
        assert fresh.budget["selected_bulk_task_count"] == 0
        cursor = await fresh.resolve_cursor(fresh_db)
        assert cursor["next_task_offset"] == 58 and cursor["next_universe_offset"] == 121
        assert cursor["resume_from_run_id"] == "run-1"
        fresh.rollover(local(0, day=22))
        assert fresh.daily_run_count == 0 and fresh.cycle_count == 1
        assert fresh.budget["scan_research_task_budget"] == 6
    finally:
        await fresh_db.close()


@pytest.mark.asyncio
async def test_load_state_once_and_never_reset_live_budget_to_an_older_snapshot():
    from strategy_factory.application.scheduling.state import SchedulerState

    db = SimpleNamespace(
        load_scheduler_state=AsyncMock(
            return_value={
                "cycle_count": 3,
                "daily_run_date": "2026-12-21",
                "daily_run_count": 2,
                "family_gate_feedback": {"carry": {"ema_submit_count": 0.5, "weak": True}},
            }
        )
    )
    state = SchedulerState()
    await asyncio.gather(state.restore(db, now=local(10)), state.restore(db, now=local(10)))
    db.load_scheduler_state.assert_awaited_once()
    state.daily_run_count += 1
    state.record_cycle({"status": "partial", "run_id": "partial", "summary": {}})
    await state.restore(db, now=local(10, 5))
    assert state.cycle_count == 4 and state.daily_run_count == 3
    assert state.family_gate_feedback["carry"]["weak"] is True
    assert state.recent_submissions is None


@pytest.mark.asyncio
async def test_legacy_open_breaker_without_timestamp_gets_one_bounded_probe_deadline():
    from strategy_factory.application.scheduling.state import SchedulerState

    db = SimpleNamespace(
        load_scheduler_state=AsyncMock(
            return_value={
                "cycle_count": 7,
                "circuit_state": "open",
                "daily_run_count": 100,
                "daily_run_date": "2026-12-20",
            }
        )
    )
    state = SchedulerState(circuit_backoff=60)
    await state.restore(db, now=local(9, 30))
    assert state.daily_run_count == 0 and state.circuit_state == "open"
    assert state.circuit_open_until == local(9, 31)
    await state.restore(db, now=local(9, 32))
    assert state.circuit_open_until == local(9, 31)


@pytest.mark.asyncio
async def test_failed_or_malformed_cycle_does_not_destroy_previous_resume_point():
    from strategy_factory.application.scheduling.state import SchedulerState

    state = SchedulerState()
    state.record_cycle(
        {
            "status": "success",
            "run_id": "best",
            "summary": {
                "bulk_stock_matrix_enabled": True,
                "bulk_stock_matrix_next_task_offset": 51,
            },
        }
    )
    for payload in (
        {"status": "failed", "run_id": "bad", "summary": {"bulk_stock_matrix_next_task_offset": 0}},
        {"status": "partial", "run_id": "timeout", "summary": {"bulk_stock_matrix_next_task_offset": None}},
        {"status": "partial", "run_id": "invalid", "summary": {"bulk_stock_matrix_next_task_offset": "oops"}},
    ):
        state.record_cycle(payload)
        assert (await state.resolve_cursor(None))["next_task_offset"] == 51
    state.record_cycle(
        {
            "status": "success",
            "run_id": "wrapped",
            "summary": {
                "bulk_stock_matrix_enabled": True,
                "bulk_stock_matrix_next_task_offset": 0,
            },
        }
    )
    assert (await state.resolve_cursor(None))["next_task_offset"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("sync", [True, False])
@pytest.mark.parametrize(
    ("receipt", "expected"),
    [
        (False, False),
        ({"ok": False}, False),
        ({"status": "refused"}, False),
        ({"error": "disk full"}, False),
        ({}, False),
        ({"payload_json": {"storage_mode": "dropped_large_payload"}}, False),
        ({"persisted": True}, True),
        (True, True),
    ],
)
async def test_checkpoint_persistence_honors_sync_and_async_receipts(receipt, expected, sync):
    from strategy_factory.application.scheduling.state import SchedulerState

    save = (lambda snapshot: receipt) if sync else AsyncMock(return_value=receipt)
    state = SchedulerState()
    assert await state.persist(SimpleNamespace(save_scheduler_state=save)) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [None, {}])
async def test_optional_and_empty_state_providers_are_supported(missing):
    from strategy_factory.application.scheduling.state import SchedulerState

    from strategy_factory.infrastructure.mcp_adapters import StrategyFactoryRepositoryAdapter

    for db in (object(), StrategyFactoryRepositoryAdapter(object()), SimpleNamespace(load_scheduler_state=lambda: missing)):
        state = SchedulerState()
        await state.restore(db, now=local(10))
        assert state.daily_run_count == 0 and state.daily_run_date == "2026-12-21"
        assert await state.persist(db) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        OSError("busy"),
        False,
        {"truncated": True},
        {"storage_mode": "dropped_large_payload"},
        {"status": "FAILED"},
        {"status": "failure", "cycle_count": 2},
        {"status": "denied"},
        {"acknowledged": False},
        {"cycle_count": 3, "accepted": False},
        {"status": "ok"},
        {"state_key": "strategy_factory_scheduler", "updated_at": "2026-12-21"},
        {"cycle_count": "not available"},
        {"daily_run_count": -1, "daily_run_date": "2026-12-21"},
        {"circuit_state": "invalid"},
    ],
)
async def test_failed_restore_blocks_overwrite_and_allows_retry(bad):
    from strategy_factory.application.scheduling.state import SchedulerState

    db = SimpleNamespace(
        load_scheduler_state=AsyncMock(
            side_effect=[
                bad,
                {
                    "cycle_count": 3,
                    "daily_run_date": "2026-12-21",
                    "daily_run_count": 5,
                },
            ]
        ),
        save_scheduler_state=AsyncMock(return_value=True),
    )
    state = SchedulerState()
    with pytest.raises(RuntimeError, match="checkpoint"):
        await state.restore(db, now=local(10))
    assert await state.persist(db) is False
    db.save_scheduler_state.assert_not_called()
    await state.restore(db, now=local(10, 1))
    assert state.cycle_count == 3 and state.daily_run_count == 5
    assert await state.persist(db)


@pytest.mark.asyncio
async def test_sqlite_checkpoint_exceeding_audit_limit_is_lossless_and_legacy_truncation_is_detected(
    tmp_path, monkeypatch
):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema
    from strategy_factory.application.scheduling.state import SchedulerState

    monkeypatch.setenv("STRATEGY_FACTORY_JSON_FIELD_MAX_BYTES", "4096")
    register_factory_schema()
    db = SQLiteAdapter(tmp_path / "oversize.sqlite3")
    await db.initialize()
    try:
        state = SchedulerState()
        await state.restore(db, now=local(10))
        state.record_cycle(
            {
                "status": "success",
                "run_id": "run-4",
                "summary": {
                    "bulk_stock_matrix_enabled": True,
                    "bulk_stock_matrix_next_task_offset": 37,
                    "bulk_stock_matrix_next_universe_offset": 0,
                    "incubation_budget_family_counts": {"trend": 0},
                },
            }
        )
        state.family_gate_feedback = {str(i): {"reason": "假" * 400} for i in range(10)}
        state.circuit_state = "open"
        state.circuit_open_until = local(11)
        state.daily_run_count = 4
        assert await state.persist(db)
        fresh = SchedulerState()
        await fresh.restore(db, now=local(10, 1))
        assert fresh.snapshot() == state.snapshot()
        assert fresh.cursor["next_task_offset"] == 37 and fresh.recent_submissions == 0
        async with db.acquire() as conn:
            await conn.execute(
                "UPDATE strategy_factory_scheduler_state SET payload_json = $1",
                '{"storage_mode":"dropped_large_payload","truncated":true}',
            )
        with pytest.raises(ValueError, match="checkpoint"):
            await db.load_scheduler_state()
        with pytest.raises(RuntimeError, match="checkpoint"):
            await SchedulerState().restore(db, now=local(10))
    finally:
        await db.close()
