"""Drive a local-market timer with durable daily and circuit-breaker limits."""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any, Awaitable, Callable

from ...contracts.stage import normalize_run_status
from ..run_models import is_product_success_status
from ..scheduler_metrics import SchedulerMetrics
from .policy import SchedulingPolicy
from .state import CheckpointUnavailable, SchedulerState

logger = logging.getLogger(__name__)


@dataclass(slots=True, kw_only=True)
class ScheduleTimer:
    policy: SchedulingPolicy
    state: SchedulerState
    metrics: SchedulerMetrics
    now: Callable[[], datetime]
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    jitter: Callable[[float, float], float] = random.uniform

    async def run(
        self,
        *,
        db_provider: Callable[[], Any],
        cycle: Callable[..., Awaitable[dict[str, Any]]],
        maintenance: Callable[..., Awaitable[Any]],
        running: Callable[[], bool],
        read_only: bool = False,
    ) -> None:
        """Wait after completion, re-evaluating the calendar and budget on every turn."""
        state, policy, metrics = self.state, self.policy, self.metrics
        # A standalone shadow has its own transient timing counters and no
        # permission to write into a scheduled primary's checkpoint.
        if read_only:
            state = SchedulerState(circuit_backoff=policy.circuit_backoff)
        while running():
            probe = False
            db = None
            try:
                db = db_provider()
                if not read_only:
                    await state.restore(db, now=policy.local(self.now()))
                now = policy.local(self.now())
                state.rollover(now)
                # A half-open probe also executes a full cycle.
                if state.daily_run_count >= policy.daily_limit:
                    midnight = datetime.combine(now.date() + timedelta(days=1), time.min, tzinfo=policy.timezone)
                    await self.sleep((midnight - now).total_seconds() + 1)
                    continue
                if state.circuit_state == "open":
                    until = state.circuit_open_until
                    if until is not None and until > now:
                        await self.sleep(min((until - now).total_seconds() + 1, 300))
                        continue
                    state.circuit_state = "half_open"
                    metrics.record_half_open_probe()
                probe = state.circuit_state == "half_open"
                if not probe:
                    wait = policy.next_wait(
                        now,
                        cycle_count=state.cycle_count,
                        recent_submissions=state.recent_submissions,
                    )
                    await self.sleep(wait)
                if not running():
                    return
                start = policy.local(self.now())
                state.rollover(start)
                metrics.record_cycle_start()
                if not probe and not read_only:
                    await maintenance(db)
                try:
                    result = await cycle(db)
                finally:
                    completed = policy.local(self.now())
                    state.rollover(completed)
                    state.daily_run_count += 1
                if read_only:
                    state.cycle_count += 1
                # A read-only observation cannot formally submit a strategy.
                # Keep primary runs on the existing product-success criterion.
                status = normalize_run_status(result.get("status"))
                success = status.value.startswith("success") if read_only else is_product_success_status(status)
                if not success:
                    raise RuntimeError(
                        f"factory cycle returned non-success status: {result.get('status') or 'missing'}"
                    )
                state.consecutive_failures = 0
                state.circuit_state = "closed"
                state.circuit_open_until = None
                state.circuit_backoff = policy.circuit_backoff
                metrics.record_cycle_success((completed - start).total_seconds(), completed)
                if not read_only:
                    metrics.ema_feedback_persisted = await state.persist(db)
            except asyncio.CancelledError:
                raise
            except CheckpointUnavailable as exc:
                # No cycle was attempted. Retry without touching the daily
                # count, circuit breaker or the checkpoint we could not read.
                logger.warning("%s", exc)
                metrics.ema_feedback_persisted = False
                if running():
                    await self.sleep(policy.retry_wait(1, jitter=self.jitter(-0.2, 0.2)))
            except Exception as exc:
                failed_at = policy.local(self.now())
                metrics.record_cycle_failure(exc, failed_at)
                if probe:
                    state.circuit_backoff = min(state.circuit_backoff * 2, 7200)
                else:
                    state.consecutive_failures += 1
                if probe or state.consecutive_failures >= policy.max_failures:
                    state.circuit_state = "open"
                    state.circuit_open_until = failed_at + timedelta(seconds=state.circuit_backoff)
                    if not probe:
                        metrics.record_circuit_trip()
                logger.error("Factory timer cycle failed: %s", exc, exc_info=True)
                if db is not None and not read_only:
                    metrics.ema_feedback_persisted = await state.persist(db)
                if not probe and running():
                    await self.sleep(policy.retry_wait(state.consecutive_failures, jitter=self.jitter(-0.2, 0.2)))
