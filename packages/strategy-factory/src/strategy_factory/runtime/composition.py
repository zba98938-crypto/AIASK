"""Bind factory services to a specific host and database before a cycle starts."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from functools import cache, partial
from inspect import Parameter, signature
from typing import Any

from ..contracts.dependencies import Clock, CloseCallback, RuntimeDependencies, RuntimeProviders, require_provider
from ..infrastructure.runtime_adapters import build_runtime_adapters
from ..infrastructure.runtime_services import registered_runtime_providers, registered_scheduler_dependencies


def bind_database_argument(callback, db_provider):
    """Opt in by declaring db_provider. Preserve legacy callback signatures."""
    if callback is None or db_provider is None:
        return callback
    try:
        argument = signature(callback).parameters.get("db_provider")
    except (TypeError, ValueError):
        return callback
    if argument is None or argument.kind not in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY):
        return callback
    if argument.default is db_provider:
        return callback
    return partial(callback, db_provider=db_provider)


def _bind_host(providers: RuntimeProviders, db_provider) -> RuntimeProviders:
    pool = bind_database_argument(providers.factor_pool_gateway, db_provider)
    if pool is not providers.factor_pool_gateway:
        # A bound pool retains evaluation state for just this scheduler.
        pool = cache(pool)
    return replace(
        providers,
        db_provider=db_provider,
        index_kline_provider=bind_database_argument(providers.index_kline_provider, db_provider),
        factor_pool_gateway=pool,
    )


def compatibility_providers(*, db=None, providers: RuntimeProviders | None = None) -> RuntimeProviders:
    if providers is None:
        providers = RuntimeProviders.from_registered(registered_runtime_providers())
    return _bind_host(providers, providers.db_provider if db is None else lambda: db)


def _resolve(factory):
    return factory() if callable(factory) else factory


def _adapters_for(providers: RuntimeProviders, database: Any):
    from ..application.research.factor_research_builder import FactorResearchBuilder

    scheduler = _resolve(providers.factor_scheduler)
    builder = FactorResearchBuilder(
        scheduler=scheduler,
        pool_provider=providers.factor_pool_gateway,
        queries=providers.factor_research_queries,
        lifecycle=providers.strategy_lifecycle_shared_runtime,
    )
    return build_runtime_adapters(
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


def compose_runtime(
    providers: RuntimeProviders,
    *,
    db: Any = None,
    clock: Clock = datetime.now,
    cancelled: Callable[[], bool] | None = None,
    close_callbacks: tuple[CloseCallback, ...] = (),
) -> RuntimeDependencies:
    database = require_provider(providers.db_provider, "db_provider")() if db is None else db
    if database is None:
        raise RuntimeError("strategy-factory requires a database; missing_provider=db_provider")

    def bound_database():
        return database

    providers = _bind_host(providers, bound_database)
    return RuntimeDependencies(
        providers=providers, db_provider=bound_database, adapters=_adapters_for(providers, database), clock=clock,
        cancelled=cancelled if cancelled is not None else lambda: False,
        close_callbacks=close_callbacks,
    )


def _missing_database():
    raise RuntimeError("strategy-factory requires runtime providers for full cycle execution; missing_provider=db_provider")


def legacy_scheduler_dependencies(
    options: dict[str, Any], *, db: Any = None, shared: bool = True, require_database: bool = False,
) -> RuntimeDependencies:
    """Snapshot direct constructor arguments and registered defaults at the public boundary."""
    providers = RuntimeProviders.from_registered(registered_runtime_providers())
    explicit = {name: value for name, value in options.items() if value is not None}
    source = explicit.get("db_provider", providers.db_provider)
    if source is None and db is None and require_database:
        _missing_database()
    database = db if db is not None else source() if source is not None else None
    if database is None and source is not None:
        raise RuntimeError("strategy-factory requires a database; missing_provider=db_provider")

    def create():
        def bound_database():
            return database

        selected = explicit.get("db_provider", bound_database if database is not None else _missing_database)
        # Pin direct-constructor factor/index callbacks to the same host as
        # the repository, even when the supplied provider is a moving lookup.
        host = _bind_host(providers, bound_database if database is not None else selected)
        adapters = explicit.get("runtime_adapters")
        if adapters is None:
            adapters = _adapters_for(host, database)
        return RuntimeDependencies(providers=host, db_provider=selected, adapters=adapters)

    return registered_scheduler_dependencies(database, explicit, create) if shared else create()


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
        dependencies = (compose_runtime(providers, db=db) if providers is not None
                        else legacy_scheduler_dependencies({}, db=db, require_database=True))
    return {"db_provider": dependencies.db_provider, "runtime_adapters": dependencies.adapters, "dependencies": dependencies}
