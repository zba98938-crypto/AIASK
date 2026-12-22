"""Bind factory services to a specific host and database before a cycle starts."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..contracts.dependencies import Clock, CloseCallback, RuntimeDependencies, RuntimeProviders, require_provider
from ..infrastructure.runtime_adapters import build_runtime_adapters
from ..infrastructure.runtime_services import registered_runtime_providers


def compatibility_providers() -> RuntimeProviders:
    return RuntimeProviders.from_registered(registered_runtime_providers())


def _resolve(factory):
    return factory() if callable(factory) else factory


def compose_runtime(
    providers: RuntimeProviders,
    *,
    db: Any = None,
    clock: Clock = datetime.now,
    cancelled: Callable[[], bool] | None = None,
    close_callbacks: tuple[CloseCallback, ...] = (),
) -> RuntimeDependencies:
    from ..application.research.factor_research_builder import FactorResearchBuilder

    database = require_provider(providers.db_provider, "db_provider")() if db is None else db
    if database is None:
        raise RuntimeError("strategy-factory requires a database; missing_provider=db_provider")
    scheduler = _resolve(providers.factor_scheduler)
    builder = FactorResearchBuilder(
        scheduler=scheduler,
        pool_provider=providers.factor_pool_gateway,
        queries=providers.factor_research_queries,
        lifecycle=providers.strategy_lifecycle_shared_runtime,
    )
    adapters = build_runtime_adapters(
        database,
        vector_engine=_resolve(providers.strategy_vector_search_engine_builder),
        autonomy_service=_resolve(providers.strategy_autonomy_service_factory),
        factor_scheduler=scheduler,
        factor_research_builder=builder,
        incubation_service=_resolve(providers.strategy_incubation_service_factory),
        incubation_pipeline_service=_resolve(providers.strategy_incubation_pipeline_service_factory),
        validation_runner=providers.validation_runner,
        risk_runner=providers.risk_runner,
    )
    return RuntimeDependencies(
        providers=providers, db_provider=lambda: database, adapters=adapters, clock=clock,
        cancelled=cancelled if cancelled is not None else lambda: False,
        close_callbacks=close_callbacks,
    )


# The public registration API predates explicit runtimes. Reuse its one active
# dispatch owner across commands only while the database and bindings match.
_legacy_scheduler: RuntimeDependencies | None = None


def _legacy_dependencies(providers: RuntimeProviders, db: Any) -> RuntimeDependencies:
    global _legacy_scheduler
    database = require_provider(providers.db_provider, "db_provider")() if db is None else db
    previous = _legacy_scheduler
    if previous is not None and not previous.closed and previous.db_provider() is database:
        earlier = previous.providers.as_kwargs()
        current = providers.as_kwargs()
        if current.keys() == earlier.keys() and all(value is earlier[name] for name, value in current.items()):
            return previous
    _legacy_scheduler = compose_runtime(providers, db=database)
    return _legacy_scheduler


def build_scheduler_runtime_kwargs(
    db: Any = None,
    *,
    providers: RuntimeProviders | None = None,
    dependencies: RuntimeDependencies | None = None,
) -> dict[str, Any]:
    """Public bridge. Existing hosts can still supply registered providers."""
    if dependencies is not None and (providers is not None or db is not None):
        raise ValueError("pass dependencies alone or provide providers and db")
    if dependencies is None:
        dependencies = compose_runtime(providers, db=db) if providers is not None else _legacy_dependencies(compatibility_providers(), db)
    return {"db_provider": dependencies.db_provider, "runtime_adapters": dependencies.adapters, "dependencies": dependencies}
