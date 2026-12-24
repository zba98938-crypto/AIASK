"""Public scheduler coordinating one timer, one serial cycle and a bounded dispatch queue."""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext, suppress
from copy import deepcopy
from datetime import datetime, time
from functools import partial
from typing import Any, Callable, Optional, TYPE_CHECKING
from uuid import uuid4

from ..contracts.dependencies import RuntimeDependencies, RuntimeProviders
from ..domain.constants import (
    FACTORY_FACTOR_REFRESH_TIMEOUT_SEC,
    FACTORY_PRE_GATE_ENABLED,
    FACTORY_READINESS_MIN_COMPLETION_RATIO,
    FACTORY_READINESS_MIN_SCORE,
    STOCK_STRATEGY_MATRIX_BATCH_SIZE,
    STOCK_STRATEGY_MATRIX_FAMILIES_PER_STOCK,
    STOCK_STRATEGY_MATRIX_GENERATION_LIMIT_PER_TASK,
    STOCK_STRATEGY_MATRIX_MAX_CANDIDATES_PER_RUN,
    STOCK_STRATEGY_MATRIX_MAX_TASKS_PER_RUN,
    STOCK_STRATEGY_MATRIX_TASKS_PER_SHARD,
    STOCK_STRATEGY_MATRIX_UNIVERSE_LIMIT,
    is_factory_factor_auto_refresh_enabled,
    is_factory_readiness_hard_block_enabled,
    is_factory_runtime_enabled,
    resolve_event_runtime_mode,
)
from ..domain.targets import _normalize_target_codes
from ..domain.trading_calendar import get_trading_calendar
from . import autonomy_lifecycle
from .cycle_runner import FactoryCycleDependencies, FactoryCycleRunner, FactoryRunContext
from .factory_execution import (
    FACTORY_ENGINE_VERSION,
    FactoryExecutionMode,
    resolve_factory_engine_version,
    resolve_factory_execution_mode,
)
from .factory_task_board import FactoryTaskBoard
from .research.matrix import StockStrategyMatrixPlanner
from .research.runner import ResearchServices
from .runtime import get_strategy_factory_package
from .scheduler_metrics import SchedulerMetrics
from .scheduling.dispatch import DispatchQueue
from .scheduling.executor import TaskExecutor
from .scheduling.factories import CycleFactories
from .scheduling.governance import attach_runtime_governance
from .scheduling.lease import claim_cycle
from .scheduling.lifecycle import PrimaryRun
from .scheduling.maintenance import EventMaintenance
from .scheduling.modes import run_in_mode
from .scheduling.persistence import persist_full_market_topn, persist_run_result
from .scheduling.planner import DispatchPlanner
from .scheduling.policy import DispatchLimits, ResearchLimits, SchedulingPolicy, seconds
from .scheduling.state import SchedulerState
from .scheduling.timer import ScheduleTimer
from .services.candidate_pipeline import CandidateServices
from .services.task_orchestrator import AutonomyReplay, TaskOrchestrator

if TYPE_CHECKING:
    from ..contracts.adapters import RuntimeAdapters
    from ..contracts.factory import (
        AutonomyGateway,
        FactorResearchGateway,
        IncubationGateway,
        RiskGateway,
        ValidationGateway,
        VectorSearchGateway,
    )

logger = logging.getLogger(__name__)


def _no_cancellation() -> None:
    pass


class StrategyFactoryScheduler:
    """Run a factory on demand, on a local-market timer, or through a bounded queue."""

    def __init__(
        self,
        run_time: time | None = None,
        *,
        db_provider: Callable[[], Any] | None = None,
        vector_gateway: VectorSearchGateway | None = None,
        validation_gateway: ValidationGateway | None = None,
        risk_gateway: RiskGateway | None = None,
        incubation_gateway: IncubationGateway | None = None,
        autonomy_gateway: AutonomyGateway | None = None,
        factor_research_gateway: FactorResearchGateway | None = None,
        runtime_adapters: RuntimeAdapters | None = None,
        dependencies: RuntimeDependencies | None = None,
        policy: SchedulingPolicy | None = None,
        dispatch_limits: DispatchLimits | None = None,
        research_limits: ResearchLimits | None = None,
    ):
        self.dependencies = dependencies
        self.providers = dependencies.providers if dependencies is not None else RuntimeProviders()
        if dependencies is not None:
            db_provider = dependencies.db_provider
            runtime_adapters = dependencies.adapters
        self._db_provider = db_provider
        self._runtime_adapters = runtime_adapters
        self._bound_db = getattr(getattr(runtime_adapters, "repository", None), "raw", None)
        self._vector_gateway = vector_gateway or getattr(runtime_adapters, "vector_search", None)
        self._validation_gateway = validation_gateway or getattr(runtime_adapters, "validation", None)
        self._risk_gateway = risk_gateway or getattr(runtime_adapters, "risk", None)
        self._incubation_gateway = incubation_gateway or getattr(runtime_adapters, "incubation", None)
        self._autonomy_gateway = autonomy_gateway or getattr(runtime_adapters, "autonomy", None)
        self._factor_research_gateway = factor_research_gateway or getattr(runtime_adapters, "factor_research", None)

        self.policy = policy or SchedulingPolicy.from_env(get_trading_calendar(), run_time)
        self._market_timezone = self.policy.timezone
        clock = dependencies.clock if dependencies is not None else datetime.now
        zone = self._market_timezone
        local = self.policy.local
        self._clock = lambda: local(clock(zone))
        self._check_cancelled = dependencies.check_cancelled if dependencies is not None else _no_cancellation
        self._state = SchedulerState(circuit_backoff=self.policy.circuit_backoff)
        self._metrics = SchedulerMetrics(uptime_start=self._now().isoformat())
        self._maintenance = EventMaintenance()
        self._task_board = FactoryTaskBoard.from_env()
        self.execution_mode = resolve_factory_execution_mode()
        self.engine_version = resolve_factory_engine_version(self.execution_mode, default=FACTORY_ENGINE_VERSION)
        self._queue = DispatchQueue(dispatch_limits or DispatchLimits.from_env(), self._clock)
        self._research_limits = research_limits or ResearchLimits.from_env()
        self._dispatch_tasks = self._queue.tasks
        self.last_run: datetime | None = None
        self.last_result: dict[str, Any] | None = None
        self._running = False
        self._task: asyncio.Task | None = None
        self._retiring: set[asyncio.Task] = set()
        self._status_reads: set[asyncio.Task] = set()
        self._run_once_task: asyncio.Task | None = None
        self._run_key: tuple | None = None
        self._closing: asyncio.Task | None = None
        self._timer = ScheduleTimer(policy=self.policy, state=self._state, metrics=self._metrics, now=self._clock)

    @property
    def schedule_mode(self) -> str:
        return self.policy.mode

    @property
    def run_time(self) -> time:
        return self.policy.run_time

    @property
    def max_daily_runs(self) -> int:
        return self.policy.daily_limit

    @property
    def _consecutive_failures(self) -> int:
        return self._state.consecutive_failures

    @property
    def _circuit_open_until(self) -> datetime | None:
        return self._state.circuit_open_until

    def _load_db(self, db=None):
        """A scheduler owns a single store, including its bound gateways and durable cursor."""
        if self._bound_db is None:
            repository = getattr(self._runtime_adapters, "repository", None)
            # The public no-provider compatibility constructor exposes an
            # unbound adapter until the first explicit run_once(db=...).
            unbound = repository is not None and getattr(repository, "raw", repository) is None
            if self._db_provider is not None and (db is None or not unbound):
                selected = self._db_provider()
            else:
                selected = db
            if selected is None:
                raise RuntimeError(
                    "strategy-factory requires runtime providers for full cycle execution; missing_provider=db_provider"
                )
            self._bound_db = selected
        if db is not None and db is not self._bound_db:
            raise ValueError("factory scheduler bound to a different database; use that store's scheduler")
        return self._bound_db

    def _now(self) -> datetime:
        return self._clock()

    def _is_market_hours(self, now: datetime) -> bool:
        return self.policy.is_market_hours(now)

    def _compute_next_wait(self, now: datetime) -> float:
        return self.policy.next_wait(
            now,
            cycle_count=self._state.cycle_count,
            recent_submissions=self._state.recent_submissions,
        )

    def get_scheduler_metrics(self) -> dict:
        self._metrics.update_family_diversity(self._state.family_gate_feedback)
        self._metrics.consecutive_failures = self._state.consecutive_failures
        return self._metrics.to_dict()

    def _ensure_open(self) -> None:
        if self._closing is not None:
            raise RuntimeError("factory scheduler closed")
        self._check_cancelled()

    async def _run_event_theme_maintenance_if_due(self, db=None) -> dict[str, Any]:
        now = self._now()
        resolved = self._load_db() if db is None and self._db_provider is not None else db
        return await self._maintenance.run(resolved, now=now, market_hours=self._is_market_hours(now))

    def start(self) -> None:
        self._ensure_open()
        if self._running:
            return
        loop = asyncio.get_running_loop()
        self._running = True
        self._task = loop.create_task(self._loop(), name="strategy-factory-scheduler")

    async def _loop(self) -> None:
        try:
            mode = resolve_factory_execution_mode(default=self.execution_mode)
            await self._timer.run(
                db_provider=self._load_db,
                cycle=partial(self.run_once, execution_mode=mode),
                read_only=mode == FactoryExecutionMode.STOCK_FIRST_OBSERVE_SHADOW,
                maintenance=self._run_event_theme_maintenance_if_due,
                running=lambda: self._running,
            )
        finally:
            if asyncio.current_task() is self._task:
                self._running = False
                self._task = None

    def stop(self) -> None:
        self._running = False
        task, self._task = self._task, None
        if task is not None and not task.done():
            self._retiring.add(task)
            task.add_done_callback(self._retiring.discard)
            task.cancel()

    async def shutdown(self) -> None:
        """Stop admission, join or cancel all work, then release owned host resources exactly once."""
        if self._closing is None:
            self._queue.closed = True
            self.stop()
            self._closing = asyncio.create_task(self._drain_and_close(), name="strategy-factory-shutdown")
        await asyncio.shield(self._closing)

    async def _drain_and_close(self) -> None:
        self._metrics.current_state = "shutting_down"
        await self._queue.close_admission()
        owned = {*self._retiring, *self._queue.tasks.values(), *self._status_reads}
        if self._run_once_task is not None:
            owned.add(self._run_once_task)
        if owned:
            # Cancelling the timer alone cannot stop a shielded single-flight cycle.
            # Wait for all finalizers, including status markers and lease cleanup,
            # even when a slow backend takes longer than the diagnostic timeout.
            grace = seconds("SHUTDOWN_GRACE_SEC", 120)
            _, pending = await asyncio.wait(owned, timeout=grace)
            for task in pending:
                if not task.cancelling():
                    task.cancel()
            if pending:
                _, slow = await asyncio.wait(pending, timeout=seconds("SHUTDOWN_CANCEL_TIMEOUT_SEC", 5))
                if slow:
                    logger.warning("Waiting for factory task cleanup: %s", [task.get_name() for task in slow])
            await asyncio.gather(*owned, return_exceptions=True)
        if self.dependencies is not None:
            await self.dependencies.aclose()

    def _factories(self) -> CycleFactories:
        return CycleFactories(
            providers=self.providers,
            vector_gateway=self._vector_gateway,
            validation_gateway=self._validation_gateway,
            risk_gateway=self._risk_gateway,
            incubation_gateway=self._incubation_gateway,
        )

    def _build_collector(self, factory_pkg):
        return self._factories().collector(factory_pkg)

    def _build_submitter(self, factory_pkg):
        return self._factories().submitter(factory_pkg)

    def _get_factor_research_gateway(self):
        if self._factor_research_gateway is None:
            raise RuntimeError(
                "strategy-factory requires runtime providers for full cycle execution; missing_provider=factor_research_gateway"
            )
        return self._factor_research_gateway

    def research_services(
        self,
        factory_pkg,
        *,
        db: Any = None,
        cursor: dict[str, Any] | None = None,
        previous_result: dict[str, Any] | None = None,
        read_only: bool = False,
        replay: AutonomyReplay | None = None,
    ) -> ResearchServices:
        repository = getattr(self._runtime_adapters, "repository", None)
        gateway_db = (
            repository if repository is not None and (db is None or getattr(repository, "raw", None) is db) else db
        )
        planner = DispatchPlanner(
            scanner_factory=factory_pkg.MarketOpportunityScanner,
            matrix=StockStrategyMatrixPlanner(),
            limits=self._research_limits,
            policy=self.policy,
            now=self._clock,
            cursor=cursor if cursor is not None else self._state.cursor,
            cycle_index=self._state.cycle_count,
            execution_mode=self.execution_mode.value,
            previous_result=previous_result,
        )
        executor = TaskExecutor(
            autonomy_gateway=self._autonomy_gateway,
            gateway_db=gateway_db,
            limits=self._research_limits,
            lifecycle=self.providers.autonomy_lifecycle_runtime or autonomy_lifecycle,
            check_cancelled=self._check_cancelled,
        )
        return ResearchServices(
            tasks=TaskOrchestrator(planner=planner, executor=executor, read_only=read_only, replay=replay),
            gateway_db=gateway_db,
            read_only=read_only,
        )

    async def _execute_factory_cycle_once(
        self,
        resolved_db,
        *,
        previous_result: dict[str, Any] | None,
        execution_mode: FactoryExecutionMode | str,
        parity_role: str = "primary",
        read_only: bool = False,
        run_id: str | None = None,
        trace_id: str | None = None,
        target_codes: list[str] | None = None,
        replay: AutonomyReplay | None = None,
        lifecycle: PrimaryRun | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        self._check_cancelled()
        start = self._now()
        mode = resolve_factory_execution_mode(execution_mode, default=self.execution_mode)
        if mode == FactoryExecutionMode.STOCK_FIRST_OBSERVE_SHADOW:
            read_only, parity_role = True, "shadow"
        trace = str(trace_id or "").strip() or f"strategy_factory:{uuid4().hex[:12]}"
        if parity_role and parity_role != "primary":
            trace += f":{parity_role}"
        context = FactoryRunContext(
            db=resolved_db,
            factory_pkg=get_strategy_factory_package(),
            runtime_adapters=self._runtime_adapters,
            start=start,
            trace_id=trace,
            run_id=str(run_id or "").strip() or f"factory_run_{int(start.timestamp())}_{uuid4().hex[:8]}",
            execution_mode=mode.value,
            engine_version=resolve_factory_engine_version(mode, default=self.engine_version),
            parity_role=parity_role or "primary",
            read_only=bool(read_only),
            target_codes=_normalize_target_codes(target_codes or [], limit=64),
            family_gate_feedback=deepcopy(self._state.family_gate_feedback),
        )
        # Resolve a legacy latest-run cursor *before* writing the running marker.
        cursor = await self._state.resolve_cursor(resolved_db) if not read_only else self._state.cursor
        bound = self._factories()
        services = FactoryCycleDependencies(
            now=self._clock,
            collector=bound.collector,
            warmup=bound.warmup,
            factor_gateway=self._factor_research_gateway,
            check_cancelled=self._check_cancelled,
            candidates=CandidateServices(
                deduplicator=bound.deduplicator,
                submitter=bound.submitter,
                task_board=None if read_only else self._task_board,
            ),
            research=self.research_services(
                context.factory_pkg,
                db=resolved_db,
                cursor=cursor,
                previous_result=previous_result,
                read_only=read_only,
                replay=replay,
            ),
        )
        scope = PrimaryRun(resolved_db, self._now) if lifecycle is None else nullcontext(lifecycle)
        async with scope as run:
            await run.begin(context)
            outcome = await FactoryCycleRunner(services, context).run()
            results = dict(outcome.result or {})
            attach_runtime_governance(results, previous_result=previous_result)
            return results, list(outcome.persistence_failures or [])

    async def _execute_factory_run_once_mode(
        self,
        resolved_db,
        *,
        previous_result,
        execution_mode,
        target_codes=None,
        lifecycle: PrimaryRun | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return await run_in_mode(
            resolved_db,
            execute_cycle=(
                partial(self._execute_factory_cycle_once, lifecycle=lifecycle)
                if lifecycle
                else self._execute_factory_cycle_once
            ),
            paper_timeout_sec=self._queue.limits.paper_timeout,
            previous_result=previous_result,
            execution_mode=execution_mode,
            target_codes=target_codes,
        )

    _persist_full_market_topn = staticmethod(persist_full_market_topn)
    _persist_run_result = staticmethod(persist_run_result)

    def _resolve_run_once_timeout_sec(self) -> float:
        return self._queue.limits.run_timeout

    async def _perform_run(
        self,
        db,
        *,
        execution_mode,
        dispatch_id: str | None,
        target_codes: list[str],
        parallel: bool,
    ) -> dict[str, Any]:
        standalone_shadow = execution_mode == FactoryExecutionMode.STOCK_FIRST_OBSERVE_SHADOW
        if not standalone_shadow:
            await self._state.restore(db, now=self._now())
        self._check_cancelled()
        async with (
            claim_cycle(
                None if parallel or standalone_shadow else self._task_board,
                execution_mode=execution_mode.value,
                dispatch_id=dispatch_id,
                target_codes=target_codes,
            ) as lease,
            self._queue.primary_run(db, dispatch_id) as lifecycle,
        ):
            timeout = self._resolve_run_once_timeout_sec()
            deadline = asyncio.timeout(timeout)
            try:
                async with deadline:
                    results, failures = await self._execute_factory_run_once_mode(
                        db,
                        previous_result=self.last_result,
                        execution_mode=execution_mode,
                        target_codes=target_codes,
                        lifecycle=lifecycle,
                    )
                    if standalone_shadow:
                        return results
                    if parallel:
                        results["summary"] = {
                            **(results.get("summary") or {}),
                            "parallel_full_cycle": True,
                            "scheduler_feedback_update_skipped": "parallel_full_cycle",
                        }
                    else:
                        pending = self._state.stage_cycle(results)
                    if dispatch_id:
                        results["summary"]["dispatch_id"] = dispatch_id
                    if lease:
                        lease.heartbeat()
                    lifecycle.saving = True
                    await self._persist_run_result(db, results, persistence_failures=failures)
                    lifecycle.saved(failures, results)
                    if not parallel and lifecycle.write_error is None:
                        self._state.publish_cycle(pending)
            except TimeoutError as exc:
                if not deadline.expired():
                    raise
                operation = "parallel dispatch" if parallel else "run_once"
                raise TimeoutError(f"StrategyFactory {operation} exceeded {timeout:g}s") from exc
            await lifecycle.reconcile(results)
            if lifecycle.write_error is None:
                self.last_run = self._now()
                self.last_result = results
            elif not parallel:
                # Never use failed attempts as input for future planning or
                # advertise the feedback and cursor that were only staged.
                summary = results["summary"]
                for key in list(summary):
                    if key.startswith("family_gate_feedback_"):
                        summary.pop(key)
                summary["scheduler_feedback_update_skipped"] = "run_write_unconfirmed"
                summary["scheduler_cycle_count"] = self._state.cycle_count
            if lease:
                lease.complete(results)
            if not parallel and lifecycle.write_error is None:
                self._metrics.ema_feedback_persisted = await self._state.persist(db)
            return results

    async def run_once(
        self,
        db=None,
        *,
        execution_mode=None,
        dispatch_id: str | None = None,
        target_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        """Join matching serial runs without dropping an unrelated target-code request."""
        self._ensure_open()
        resolved_db = self._load_db(db)
        mode = resolve_factory_execution_mode(execution_mode, default=self.execution_mode)
        codes = _normalize_target_codes(target_codes or [], limit=64)
        key = (id(resolved_db), mode, dispatch_id, tuple(codes))
        while True:
            self._ensure_open()
            task = self._run_once_task
            if task is None or task.done():
                # No await between checking slot ownership and assigning a task.
                task = asyncio.create_task(
                    self._perform_run(
                        resolved_db, execution_mode=mode, dispatch_id=dispatch_id, target_codes=codes, parallel=False
                    ),
                    name="strategy-factory-run-once",
                )
                self._run_once_task, self._run_key = task, key
                task.add_done_callback(self._finish_serial)
            elif task.get_loop() is not asyncio.get_running_loop():
                reason = "run_once_in_progress_other_event_loop"
                return {
                    "status": "skipped",
                    "reason": reason,
                    "summary": {
                        "skipped": True,
                        "skip_reason": reason,
                        "last_run": self.last_run.isoformat() if self.last_run else None,
                        "last_status": (self.last_result or {}).get("status"),
                    },
                }
            if key == self._run_key:
                return await asyncio.shield(task)
            # A different request must keep its own inputs and result.
            with suppress(Exception):
                await asyncio.shield(task)

    def _finish_serial(self, task: asyncio.Task) -> None:
        if self._run_once_task is task:
            self._run_once_task = self._run_key = None
        if not task.cancelled():
            task.exception()  # The sole waiter may have cancelled its shield.

    async def dispatch_run(
        self,
        db=None,
        *,
        execution_mode=None,
        target_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        self._ensure_open()
        return await self._queue.enqueue(
            self._load_db(db),
            mode=resolve_factory_execution_mode(execution_mode, default=self.execution_mode),
            engine=self.engine_version,
            target_codes=_normalize_target_codes(target_codes or [], limit=64),
            run=partial(self._perform_run, parallel=True) if self._queue.limits.parallel else self.run_once,
        )

    async def get_dispatch_status(self, dispatch_id: str, db=None) -> Optional[dict[str, Any]]:
        self._ensure_open()
        repository = self._load_db(db)
        read = asyncio.create_task(self._queue.get(repository, dispatch_id), name="factory-dispatch-status")
        self._status_reads.add(read)
        try:
            return await read
        finally:
            self._status_reads.discard(read)

    def status(self) -> dict:
        bulk_window_state = self.policy.bulk_window(self._now())
        bulk_stock_matrix_cursor = self._state.cursor
        bulk_stock_matrix_config = {
            "enabled": bool(self.policy.matrix_enabled),
            "universe_limit": int(STOCK_STRATEGY_MATRIX_UNIVERSE_LIMIT),
            "families_per_stock": int(STOCK_STRATEGY_MATRIX_FAMILIES_PER_STOCK),
            "max_tasks_per_run": int(STOCK_STRATEGY_MATRIX_MAX_TASKS_PER_RUN),
            "max_candidates_per_run": int(STOCK_STRATEGY_MATRIX_MAX_CANDIDATES_PER_RUN),
            "generation_limit_per_task": int(STOCK_STRATEGY_MATRIX_GENERATION_LIMIT_PER_TASK),
            "batch_size": int(STOCK_STRATEGY_MATRIX_BATCH_SIZE),
            "bulk_concurrency": int(self._research_limits.bulk_concurrency),
            "run_window": str(self.policy.matrix_window),
            "run_window_active": bool(bulk_window_state.get("run_window_active")),
            "run_window_current_period": bulk_window_state.get("current_period"),
            "tasks_per_shard": int(STOCK_STRATEGY_MATRIX_TASKS_PER_SHARD),
            "pre_gate_enabled": bool(FACTORY_PRE_GATE_ENABLED),
        }
        last_summary = (self.last_result or {}).get("summary") if self.last_result else None
        latest_parity_result = dict((self.last_result or {}).get("parity_result") or {})
        effective_execution_mode = (
            str((self.last_result or {}).get("execution_mode") or "").strip()
            or resolve_factory_execution_mode(
                getattr(self, "execution_mode", FactoryExecutionMode.LEGACY_PRIMARY),
                default=FactoryExecutionMode.LEGACY_PRIMARY,
            ).value
        )
        active_dispatch_ids = self._queue.active_ids()
        return {
            "running": self._running,
            "schedule_mode": self.schedule_mode,
            "run_time": str(self.run_time),
            "execution_mode": effective_execution_mode,
            "engine_version": str(getattr(self, "engine_version", None) or FACTORY_ENGINE_VERSION),
            "runtime_enabled": is_factory_runtime_enabled(),
            "event_runtime_mode": resolve_event_runtime_mode(),
            "factor_auto_refresh_enabled": is_factory_factor_auto_refresh_enabled(),
            "factor_refresh_timeout_sec": FACTORY_FACTOR_REFRESH_TIMEOUT_SEC,
            "readiness_hard_block_enabled": is_factory_readiness_hard_block_enabled(),
            "readiness_min_score": FACTORY_READINESS_MIN_SCORE,
            "readiness_min_completion_ratio": FACTORY_READINESS_MIN_COMPLETION_RATIO,
            "last_run": str(self.last_run) if self.last_run else None,
            "last_result": self.last_result,
            "last_summary": last_summary,
            "latest_parity_result": latest_parity_result or None,
            "scheduler_slo": dict((last_summary or {}).get("scheduler_slo") or {}) if last_summary else None,
            "architecture_review": dict((last_summary or {}).get("architecture_review") or {})
            if last_summary
            else None,
            "bulk_stock_matrix_config": bulk_stock_matrix_config,
            "bulk_stock_matrix_cursor": bulk_stock_matrix_cursor,
            "daily_run_count": self._state.daily_run_count,
            "max_daily_runs": self.max_daily_runs,
            "cycle_count": self._state.cycle_count,
            "active_dispatch_id": next(reversed(self._queue.running), None),
            "active_dispatch_ids": active_dispatch_ids,
            "active_dispatch_count": len(active_dispatch_ids),
            "dispatch_concurrency_limit": self._queue.limits.capacity,
            "parallel_full_cycles": self._queue.limits.parallel,
            "latest_dispatch_id": self._queue.latest_id,
        }
