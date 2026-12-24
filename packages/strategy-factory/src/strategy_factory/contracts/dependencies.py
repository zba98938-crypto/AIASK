"""Typed host inputs and ownership of a single factory run environment."""
from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, fields
from datetime import datetime, tzinfo
from typing import Any, Protocol, TypeVar

from .adapters import RuntimeAdapters
from .factor_queries import FactorResearchQueries
from .factory import FactorPoolGateway
from .quality_queries import QualityQueries

T = TypeVar("T")
Factory = Callable[..., Any]
CloseCallback = Callable[[], Awaitable[None] | None]
Clock = Callable[[tzinfo | None], datetime]


def require_provider(value: T | None, name: str) -> T:
    if value is None:
        raise RuntimeError(f"strategy-factory requires runtime providers for full cycle execution; missing_provider={name}")
    return value


class FactorScheduler(Protocol):
    def status(self) -> dict[str, Any]: ...
    async def run_once(self) -> dict[str, Any]: ...


class Sentiment(Protocol):
    def calculate_fear_greed_index(self, *args: Any, **kwargs: Any) -> dict[str, Any]: ...


class AutonomyLifecycle(Protocol):
    AUTONOMY_PHASE_ORDER: tuple[str, ...]
    def summarize_autonomy_lifecycle(self, lifecycle: dict[str, Any] | None) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class RuntimeProviders:
    """Provider factories stay lazy. They are never looked up by name during a cycle."""

    db_provider: Callable[[], Any] | None = None
    sentiment_analyzer: Sentiment | None = None
    index_kline_provider: Factory | None = None
    event_context_builder: Factory | None = None
    financial_semantic_service_factory: Factory | None = None
    runtime_warmup_runner: Factory | None = None

    factor_scheduler: Callable[[], FactorScheduler | None] | None = None
    factor_pool_gateway: Callable[[], FactorPoolGateway | None] | None = None
    factor_research_queries: FactorResearchQueries | None = None
    quality_queries: QualityQueries | None = None
    strategy_autonomy_service_factory: Factory | None = None
    autonomy_lifecycle_runtime: AutonomyLifecycle | None = None
    strategy_dsl_compiler: Factory | None = None
    strategy_llm_provider_loader: Factory | None = None

    validation_runner: Factory | None = None
    risk_runner: Factory | None = None
    strategy_incubation_service_factory: Factory | None = None
    strategy_incubation_pipeline_service_factory: Factory | None = None
    strategy_runtime_control_service: Factory | None = None
    strategy_runtime_risk_service_factory: Factory | None = None
    strategy_promotion_pipeline_service: Factory | None = None
    strategy_lifecycle_shared_runtime: Any = None
    strategy_lifecycle_scan_runner: Factory | None = None
    execution_audit_snapshot_builder: Factory | None = None
    closure_review_builder: Factory | None = None

    strategy_vector_platform_factory: Factory | None = None
    strategy_vector_search_engine_builder: Factory | None = None
    strategy_vector_profile_builder: Factory | None = None
    strategy_vector_governance_service_factory: Factory | None = None
    strategy_domain_projection_service_factory: Factory | None = None

    factor_mining_support_factory: Factory | None = None
    incubation_runtime_support_factory: Factory | None = None
    market_event_ingest_support_factory: Factory | None = None
    signal_tracker_runtime_support_factory: Factory | None = None
    # Older hosts supply these additional public aliases.
    factor_mining_factory: Factory | None = None
    incubation_runtime_factory: Factory | None = None
    market_event_ingest_runner: Factory | None = None
    signal_tracker_runtime_factory: Factory | None = None

    @classmethod
    def from_registered(cls, providers: Mapping[str, Any]) -> RuntimeProviders:
        """Translate the compatibility registry once. Ignore unrelated extensions."""
        return cls(**{f.name: providers[f.name] for f in fields(cls) if f.name in providers})

    def as_kwargs(self) -> dict[str, Any]:
        return {f.name: value for f in fields(self) if (value := getattr(self, f.name)) is not None}


def _not_cancelled() -> bool:
    return False


class RuntimeDependencies:
    """Bind one scheduler to its providers, including explicit ownership of cleanup.

    Injected services, database connections and adapters are borrowed. Only the
    callbacks supplied by the owner run at shutdown. Concurrent closers join
    the same task, including when one waiter is itself cancelled.
    """

    def __init__(
        self,
        *,
        providers: RuntimeProviders,
        db_provider: Callable[[], Any],
        adapters: RuntimeAdapters,
        clock: Clock = datetime.now,
        cancelled: Callable[[], bool] = _not_cancelled,
        close_callbacks: tuple[CloseCallback, ...] = (),
    ):
        self.providers = providers
        self.db_provider = db_provider
        self.adapters = adapters
        self.clock = clock
        self.cancelled = cancelled
        self._closers: list[CloseCallback] = []
        for callback in close_callbacks:
            if not any(callback is previous or (
                inspect.ismethod(callback) and inspect.ismethod(previous)
                and callback.__self__ is previous.__self__ and callback.__func__ is previous.__func__
            ) for previous in self._closers):
                self._closers.append(callback)
        self._closing: asyncio.Task[None] | None = None
        self._scheduler: Any = None

    def scheduler(self, factory: Callable[[], T]) -> T:
        if self._closing is not None:
            raise RuntimeError("factory runtime closed")
        if self._scheduler is None:
            self._scheduler = factory()
        return self._scheduler

    def check_cancelled(self) -> None:
        if self._closing is not None or self.cancelled():
            raise asyncio.CancelledError("factory runtime cancelled")

    async def _release(self) -> None:
        failure = None
        while self._closers:
            try:
                result = self._closers.pop()()
                if inspect.isawaitable(result):
                    await result
            except (Exception, asyncio.CancelledError) as exc:
                if failure is None:
                    failure = exc
                else:
                    failure.add_note(f"Additional cleanup failure: {exc!r}")
        self._scheduler = None
        if failure is not None:
            raise failure

    @property
    def closed(self) -> bool:
        return self._closing is not None

    async def aclose(self) -> None:
        if self._closing is None:
            self._closing = asyncio.create_task(self._release(), name="factory-runtime-close")
        elif self._closing.done():
            return
        await asyncio.shield(self._closing)
