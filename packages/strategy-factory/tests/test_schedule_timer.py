"""An injected local clock validates timer ordering without real sleeps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from strategy_factory.application.scheduler_metrics import SchedulerMetrics
from strategy_factory.application.scheduling.policy import SchedulingPolicy
from strategy_factory.application.scheduling.state import SchedulerState
from strategy_factory.application.scheduling.timer import ScheduleTimer

TZ = ZoneInfo("Asia/Shanghai")


class Clock:
    def __init__(self, hour=10):
        self.local = datetime(2026, 12, 21, hour, tzinfo=TZ)
        self.waits = []

    def now(self):
        return self.local

    async def sleep(self, seconds):
        self.waits.append(seconds)
        if len(self.waits) > 10:
            pytest.fail("timer made no progress")
        self.local += timedelta(seconds=seconds)


def make_timer(clock, **kwargs):
    policy = SchedulingPolicy(
        calendar=SimpleNamespace(is_trading_day=lambda d: d.weekday() < 5),
        startup_delay=5,
        adaptive=False,
        market_interval=71,
        off_hours_interval=185,
        daily_limit=kwargs.pop("daily_limit", 8),
        **kwargs,
    )
    return ScheduleTimer(
        policy=policy,
        state=SchedulerState(circuit_backoff=policy.circuit_backoff),
        metrics=SchedulerMetrics(),
        now=clock.now,
        sleep=clock.sleep,
        jitter=lambda *_: 0,
    )


@pytest.mark.asyncio
async def test_intervals_are_measured_from_completion_and_midnight_resets_restored_daily_limit():
    clock = Clock()
    timer = make_timer(clock, daily_limit=2)
    starts = []
    db = SimpleNamespace(save_scheduler_state=AsyncMock())

    async def cycle(repo):
        assert repo is db
        starts.append(clock.now())
        clock.local += timedelta(seconds=127)
        result = {"status": "success"}
        timer.state.record_cycle(result)
        return result

    await timer.run(db_provider=lambda: db, cycle=cycle, maintenance=AsyncMock(), running=lambda: len(starts) < 3)
    assert starts[0].strftime("%H:%M:%S") == "10:00:05"
    assert (starts[1] - starts[0]).total_seconds() == 127 + 71
    assert starts[2] == datetime(2026, 12, 22, 0, 3, 6, tzinfo=TZ)
    assert timer.state.daily_run_count == 1
    assert db.save_scheduler_state.await_args.args[0]["daily_run_count"] == 1
    assert timer.metrics.total_cycles == 3 and timer.metrics.avg_cycle_duration_sec == 127
    restart = make_timer(clock, daily_limit=1)
    db.load_scheduler_state = AsyncMock(return_value=db.save_scheduler_state.await_args.args[0])
    work = AsyncMock(return_value={"status": "success"})
    await restart.run(
        db_provider=lambda: db, cycle=work, maintenance=AsyncMock(), running=lambda: work.await_count == 0
    )
    assert clock.now() == datetime(2026, 12, 23, 0, 3, 6, tzinfo=TZ)


@pytest.mark.asyncio
async def test_failed_cycle_opens_then_backs_off_a_probe_and_resets_only_after_product_success():
    clock = Clock()
    timer = make_timer(clock, max_failures=1, circuit_backoff=80, failure_backoff=30)
    db = SimpleNamespace(save_scheduler_state=AsyncMock())
    work = AsyncMock(
        side_effect=[{"status": "partial_infra"}, {"status": "success_observe_only"}, {"status": "success"}]
    )
    maintain = AsyncMock()
    await timer.run(db_provider=lambda: db, cycle=work, maintenance=maintain, running=lambda: work.await_count < 3)
    assert clock.waits == [5, 30, 51, 161]
    assert maintain.await_count == 1
    assert timer.metrics.total_cycles == 3 and timer.metrics.failed_cycles == 2
    assert timer.metrics.circuit_breaker_trips == 1 and timer.metrics.circuit_breaker_half_open_probes == 2
    assert timer.state.circuit_state == "closed" and timer.state.circuit_backoff == 80
    assert timer.state.circuit_open_until is None and timer.state.consecutive_failures == 0
    assert [entry.args[0]["circuit_state"] for entry in db.save_scheduler_state.await_args_list] == [
        "open",
        "open",
        "closed",
    ]


@pytest.mark.asyncio
async def test_durable_daily_counter_uses_schedule_timezone_if_host_clock_reports_utc():
    clock = Clock(hour=1)
    timer = make_timer(clock, daily_limit=1)
    timer.now = lambda: clock.local.astimezone(timezone.utc)
    db = SimpleNamespace(
        load_scheduler_state=AsyncMock(
            return_value={
                "daily_run_date": "2026-12-21",
                "daily_run_count": 1,
                "cycle_count": 1,
            }
        ),
        save_scheduler_state=AsyncMock(),
    )
    work = AsyncMock(return_value={"status": "success"})
    await timer.run(db_provider=lambda: db, cycle=work, maintenance=AsyncMock(), running=lambda: work.await_count == 0)
    assert clock.now() == datetime(2026, 12, 22, 0, 3, 6, tzinfo=TZ)
    assert timer.state.daily_run_date == "2026-12-22" and timer.state.daily_run_count == 1


@pytest.mark.asyncio
async def test_read_only_timer_respects_interval_without_running_maintenance_or_overwriting_a_primary_checkpoint():
    clock = Clock()
    timer = make_timer(clock)
    db = SimpleNamespace(save_scheduler_state=AsyncMock())
    work = AsyncMock(return_value={"status": "success_observe_only"})
    maintenance = AsyncMock()
    await timer.run(
        db_provider=lambda: db,
        cycle=work,
        maintenance=maintenance,
        running=lambda: work.await_count < 2,
        read_only=True,
    )
    assert clock.waits == [5, 71]
    db.save_scheduler_state.assert_not_called()
    maintenance.assert_not_called()
    assert timer.metrics.successful_cycles == 2 and timer.metrics.failed_cycles == 0
    assert timer.state.cycle_count == timer.state.daily_run_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [{"status": "partial_infra"}, RuntimeError("cycle failed")])
async def test_half_open_probes_obey_the_daily_budget_even_when_previous_probe_failed(first):
    clock = Clock()
    timer = make_timer(clock, daily_limit=1, max_failures=1, circuit_backoff=30, failure_backoff=30)
    db = SimpleNamespace(save_scheduler_state=AsyncMock())
    dates = []
    outcomes = iter([first, {"status": "partial_infra"}, {"status": "success"}])

    async def run_once(db):
        dates.append(clock.now().date().isoformat())
        result = next(outcomes)
        if isinstance(result, Exception):
            raise result
        return result

    await timer.run(db_provider=lambda: db, cycle=run_once, maintenance=AsyncMock(), running=lambda: len(dates) < 3)
    assert dates == ["2026-12-21", "2026-12-22", "2026-12-23"]
    assert [call.args[0]["daily_run_count"] for call in db.save_scheduler_state.await_args_list] == [1, 1, 1]
    assert timer.metrics.circuit_breaker_half_open_probes == 2


@pytest.mark.asyncio
async def test_restore_outage_retries_without_consuming_or_overwriting_the_daily_budget():
    clock = Clock()
    timer = make_timer(clock, daily_limit=1, max_failures=1, failure_backoff=30)
    db = SimpleNamespace(
        load_scheduler_state=AsyncMock(
            side_effect=[
                OSError("checkpoint temporarily unreadable"),
                {
                    "daily_run_date": "2026-12-21",
                    "daily_run_count": 1,
                    "cycle_count": 7,
                    "circuit_state": "open",
                    "circuit_open_until": "2026-12-22T00:05:00+08:00",
                },
            ]
        ),
        save_scheduler_state=AsyncMock(return_value=True),
    )
    cycle = AsyncMock(return_value={"status": "success"})
    maintenance = AsyncMock()
    await timer.run(
        db_provider=lambda: db,
        cycle=cycle,
        maintenance=maintenance,
        running=lambda: cycle.await_count == 0,
    )
    assert db.load_scheduler_state.await_count == 2
    assert clock.now() == datetime(2026, 12, 22, 0, 5, 1, tzinfo=TZ)
    assert timer.metrics.circuit_breaker_trips == timer.metrics.failed_cycles == 0
    assert timer.metrics.circuit_breaker_half_open_probes == 1
    assert timer.state.cycle_count == 7
    maintenance.assert_not_called()
    db.save_scheduler_state.assert_awaited_once()
