"""Factory SQL storage and capability checks for external repository implementations."""

from __future__ import annotations

import logging
from typing import Any, Iterable

from aiask_quant_core.storage.sqlite import SQLiteAdapter
from aiask_quant_core.storage.sqlite.repository import (
    SQLiteRepository,
    register_repository_provider,
)
from aiask_quant_core.storage.sqlite.value_codecs import SQLiteValueCodecs

from ..contracts.storage import (
    FACTORY_DOMAIN_REPOSITORY_METHODS,
    MARKET_DATA_REPOSITORY_METHODS,
    OPTIONAL_FACTORY_METHODS,
)
from .storage._strategy_crud_core import _StrategyCrudCoreMixin
from .storage._strategy_crud_market import _StrategyCrudMarketMixin
from .storage._strategy_crud_quality import _StrategyCrudQualityMixin
from .storage._strategy_crud_utils import _StrategyCrudUtilsMixin
from .storage.lifecycle_scan import LifecycleScanMixin
from .storage.signal_tracking import SignalTrackingMixin
from .storage.strategy_ai_repos.dispatch import _DispatchMixin
from .storage.strategy_ai_repos.events import _EventsMixin
from .storage.strategy_ai_repos.factory_control import _FactoryControlMixin
from .storage.strategy_ai_repos.factory_runs import _FactoryRunsMixin
from .storage.strategy_ai_repos.lineage import _LineageMixin
from .storage.strategy_ai_repos.mappers import _MappersMixin
from .storage.strategy_ai_repos.outbox import _OutboxMixin
from .storage.strategy_ai_repos.reads import _ReadsMixin
from .storage.strategy_ai_repos.theme_graph import _ThemeGraphMixin
from .storage.strategy_ai_repos.topn_scores import _TopnScoresMixin
from .storage.strategy_ai_repos.writes import _WritesMixin
from .storage.strategy_incubation_repos.closure_snapshots import _ClosureSnapshotsMixin
from .storage.strategy_incubation_repos.execution_acceptance import (
    _ExecutionAcceptanceMixin,
)
from .storage.strategy_incubation_repos.incubation_metrics import (
    _IncubationMetricsMixin,
)
from .storage.strategy_incubation_repos.mappers import _IncMappersMixin
from .storage.strategy_incubation_repos.reads import _IncReadsMixin
from .storage.strategy_incubation_repos.signal_evidence import _SignalEvidenceMixin
from .storage.strategy_incubation_repos.trade_audit import _TradeAuditMixin
from .storage.strategy_incubation_repos.trade_positions import _TradePositionsMixin
from .storage.strategy_incubation_repos.writes import _IncWritesMixin
from .storage.strategy_runtime import StrategyRuntimeMixin
from .storage.strategy_trade_prediction import StrategyTradePredictionMixin
from .storage.strategy_vector import StrategyVectorMixin

logger = logging.getLogger(__name__)

# Only this explicit surface is forwarded by the legacy aggregate. Driver
# operations and implementation helpers stay private to their owner.
FACTORY_SQLITE_METHODS = frozenset({
    "deliver_factory_evidence",
    "_decode_strategy_row", "acknowledge_strategy_runtime_alert",
    "aggregate_trade_prediction_matrix", "backfill_strategy_signal_evidence_native",
    "backfill_trade_position_links", "bulk_upsert_theme_exposure", "claim_event_outbox",
    "claim_factory_run", "claim_lifecycle_scan", "cleanup_strategy_vector_history",
    "count_strategies_by_type", "count_strategy_factory_full_market_scores",
    "create_strategy_factory_dispatch", "ensure_strategy_vector_index_item_sqlite_python_index",
    "ensure_strategy_vector_profile_sqlite_python_index",
    "find_active_diagnostic_observation_by_fingerprint", "finish_lifecycle_scan_item",
    "get_daily_snapshot", "get_event_outbox_status", "get_execution_audit_verification",
    "get_factory_market_internal_snapshot", "get_factory_run", "get_incubation_factory_health",
    "get_latest_execution_audit_snapshot", "get_latest_factory_run",
    "get_latest_governance_report_snapshot", "get_latest_strategy_closure_snapshot",
    "get_latest_strategy_factory_run", "get_latest_strategy_factory_topn_snapshot",
    "get_latest_strategy_incubation_metric", "get_latest_strategy_incubation_pipeline_snapshot",
    "get_latest_strategy_projection_snapshot", "get_latest_strategy_promotion_review",
    "get_latest_strategy_quality_report", "get_latest_strategy_runtime_alert",
    "get_latest_strategy_runtime_risk_snapshot", "get_latest_strategy_signal_event_snapshot",
    "get_latest_strategy_vector_index_snapshot", "get_paper_observation_backlog_status",
    "get_pending_forward_returns", "get_reviews", "get_signal_stats", "get_signals",
    "get_signals_public", "get_strategy", "get_strategy_factory_dispatch",
    "get_strategy_factory_run", "get_strategy_factory_topn_snapshot",
    "get_strategy_generation_experiment", "get_strategy_incubation_account",
    "get_strategy_metrics", "get_strategy_paper_session", "get_strategy_quality_report",
    "get_strategy_runtime_control", "get_strategy_trade_audit_summary",
    "get_strategy_trade_position", "get_strategy_trade_prediction", "get_strategy_vector_health",
    "get_theme_exposure_status", "get_theme_node", "heartbeat_factory_run", "is_subscribed",
    "lifecycle_scan_progress", "list_active_paper_observation_strategies",
    "list_company_concept_blocks", "list_daily_snapshots",
    "list_diagnostic_observation_strategies", "list_event_injections", "list_event_outbox_state",
    "list_event_task_lineage", "list_factory_company_theme_exposures",
    "list_factory_event_clusters", "list_factory_event_signals",
    "list_factory_market_internal_snapshots", "list_factory_runs", "list_factory_task_evidence",
    "list_factory_theme_definitions", "list_governance_report_snapshots", "list_industry_blocks",
    "list_paper_observation_strategies", "list_signal_forward_returns", "list_strategies",
    "list_strategy_candidate_evidence", "list_strategy_domain_events",
    "list_strategy_factory_dispatches", "list_strategy_factory_full_market_scores",
    "list_strategy_factory_run_artifact_refs", "list_strategy_factory_run_artifacts",
    "list_strategy_factory_runs", "list_strategy_generation_experiments",
    "list_strategy_incubation_accounts", "list_strategy_incubation_metrics",
    "list_strategy_incubation_pipeline_snapshots", "list_strategy_projection_snapshots",
    "list_strategy_promotion_reviews", "list_strategy_quality_reports",
    "list_strategy_runtime_alerts", "list_strategy_runtime_controls",
    "list_strategy_runtime_risk_events", "list_strategy_runtime_risk_snapshots",
    "list_strategy_signal_event_snapshots", "list_strategy_signal_evidence",
    "list_strategy_status_events", "list_strategy_task_runs",
    "list_strategy_trade_position_fills", "list_strategy_trade_positions",
    "list_strategy_trade_prediction_outcomes", "list_strategy_trade_predictions",
    "list_strategy_vector_hnsw_indexes", "list_strategy_vector_index_items",
    "list_strategy_vector_index_snapshots", "list_strategy_vector_profiles",
    "list_submitted_strategies_for_dedup", "list_theme_edges", "list_theme_exposure",
    "list_theme_nodes", "list_user_strategies", "list_user_subscriptions",
    "list_vector_index_registry", "load_scheduler_state", "mark_event_outbox_failed",
    "mark_event_outbox_processed", "patch_event_injection", "prune_strategy_domain_events",
    "reclaim_stale_strategy_task_runs", "record_factory_worker_launch",
    "recover_stale_factory_runs", "refresh_strategy_trade_position", "release_factory_lock",
    "release_lifecycle_scan", "replace_strategy_factory_full_market_scores",
    "replace_strategy_vector_index_items", "request_factory_run", "reserve_lifecycle_scan_item",
    "resolve_strategy_runtime_alerts", "resolve_strategy_runtime_risk_event",
    "run_execution_audit_acceptance", "save_calibration_model", "save_daily_snapshot",
    "save_elimination_log", "save_factory_company_theme_exposure", "save_factory_event_cluster",
    "save_factory_event_signal", "save_factory_market_internal_snapshot",
    "save_factory_task_evidence", "save_factory_theme_definition", "save_forward_returns",
    "save_forward_returns_batch", "save_governance_report_snapshot", "save_review",
    "save_scheduler_state", "save_signals", "save_strategy", "save_strategy_candidate_evidence",
    "save_strategy_domain_event", "save_strategy_factory_run",
    "save_strategy_factory_run_artifact", "save_strategy_factory_topn_snapshot",
    "save_strategy_generation_experiment", "save_strategy_incubation_account",
    "save_strategy_incubation_metric", "save_strategy_incubation_pipeline_snapshot",
    "save_strategy_lineage", "save_strategy_metrics", "save_strategy_paper_session",
    "save_strategy_projection_snapshot", "save_strategy_promotion_review",
    "save_strategy_quality_report", "save_strategy_runtime_alert",
    "save_strategy_runtime_control", "save_strategy_runtime_risk_event",
    "save_strategy_runtime_risk_snapshot", "save_strategy_signal_event_snapshot",
    "save_strategy_signal_evidence", "save_strategy_task_run", "save_strategy_trade_position",
    "save_strategy_trade_position_fill", "save_strategy_trade_prediction",
    "save_strategy_trade_prediction_outcome", "save_strategy_vector_index_snapshot",
    "save_strategy_vector_profile", "save_vector_index_registry",
    "search_strategy_vector_index_items_by_embedding",
    "search_strategy_vector_profiles_by_embedding", "subscribe_strategy",
    "summarize_strategy_trade_predictions", "touch_strategy_paper_session",
    "transition_factory_run", "unsubscribe_strategy", "update_event_outcome",
    "update_event_task_lineage_gates", "update_strategy_factory_dispatch",
    "update_strategy_fields", "update_strategy_status", "update_strategy_task_run",
    "upsert_event_injection", "upsert_event_task_lineage", "upsert_execution_audit_snapshot",
    "upsert_strategy_closure_snapshot", "upsert_theme_edge", "upsert_theme_exposure",
    "upsert_theme_node",
})


class SQLiteFactoryRepository(
    _StrategyCrudUtilsMixin,
    _StrategyCrudCoreMixin,
    _StrategyCrudMarketMixin,
    _StrategyCrudQualityMixin,
    LifecycleScanMixin,
    SignalTrackingMixin,
    StrategyRuntimeMixin,
    StrategyVectorMixin,
    StrategyTradePredictionMixin,
    _DispatchMixin,
    _EventsMixin,
    _FactoryControlMixin,
    _FactoryRunsMixin,
    _LineageMixin,
    _MappersMixin,
    _OutboxMixin,
    _ReadsMixin,
    _ThemeGraphMixin,
    _TopnScoresMixin,
    _WritesMixin,
    _ClosureSnapshotsMixin,
    _ExecutionAcceptanceMixin,
    _IncubationMetricsMixin,
    _IncMappersMixin,
    _IncReadsMixin,
    _SignalEvidenceMixin,
    _TradeAuditMixin,
    _TradePositionsMixin,
    _IncWritesMixin,
    SQLiteValueCodecs,
    SQLiteRepository,
):
    """Domain operations on the driver's handle, with narrow reads for other domains."""

    def __init__(self, driver):
        super().__init__(driver)
        self.market = driver.market
        self.paper_ledger = driver.paper_ledger
        self.get_vector_backend = driver.get_vector_backend
        self.supports_sqlite_python = driver.supports_sqlite_python


def register_factory_repository() -> None:
    """Bind the SQL implementation at the same host boundary as the schema."""
    register_repository_provider(SQLiteFactoryRepository, FACTORY_SQLITE_METHODS)


class FactoryRepositoryError(RuntimeError):
    """Raised when a required factory-domain capability is absent."""


class MissingCapability(FactoryRepositoryError):
    """The injected connection does not implement a required method."""

    def __init__(self, method: str):
        super().__init__(
            f"factory-domain repository capability missing: {method}. "
            "The host connection must implement it, or the caller must degrade."
        )
        self.method = method


class FactoryRepository:
    """Typed facade over the factory-domain surface of an injected connection.

    Deliberately thin: it forwards rather than reimplements, so there is exactly
    one SQL implementation and no chance of the two drifting.
    """

    #: Methods this facade is willing to forward. Market-data reads are excluded
    #: by construction so the facade cannot become a backdoor to them.
    domain_methods: tuple[str, ...] = tuple(FACTORY_DOMAIN_REPOSITORY_METHODS)

    def __init__(self, connection: Any):
        if connection is None:
            raise FactoryRepositoryError("FactoryRepository requires a connection")
        self._connection = connection
        # Other hosts may use "factory" for unrelated application metadata.
        self._repository = getattr(connection, "factory", connection) if isinstance(connection, SQLiteAdapter) else connection

    # --- capability inspection ------------------------------------------------

    @property
    def connection(self) -> Any:
        """The underlying connection, for code that still needs direct access."""
        return self._connection

    def _declares(self, method: str) -> bool:
        return method in self.domain_methods or method in OPTIONAL_FACTORY_METHODS

    def supports(self, method: str) -> bool:
        return self._declares(method) and callable(getattr(self._repository, method, None))

    def missing_capabilities(self) -> list[str]:
        """Factory-domain methods the injected connection does not implement."""
        return sorted(name for name in self.domain_methods if not self.supports(name))

    def capability_report(self) -> dict[str, Any]:
        """Structured readiness summary, suitable for a preflight payload."""
        missing = self.missing_capabilities()
        return {
            "connection_type": type(self._connection).__name__,
            "declared": len(self.domain_methods),
            "available": len(self.domain_methods) - len(missing),
            "missing": missing,
            "ready": not missing,
        }

    # --- forwarding ----------------------------------------------------------

    def _resolve(self, method: str) -> Any:
        if method in MARKET_DATA_REPOSITORY_METHODS:
            raise FactoryRepositoryError(
                f"{method} reads market data and is not part of the factory domain; "
                "use the market-data provider directly"
            )
        if not self._declares(method):
            raise FactoryRepositoryError(
                f"{method} is not a declared factory-domain method"
            )
        bound = getattr(self._repository, method, None)
        if not callable(bound):
            raise MissingCapability(method)
        return bound

    async def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Await a factory-domain method on the injected connection."""
        return await self._resolve(method)(*args, **kwargs)

    async def try_call(
        self,
        method: str,
        *args: Any,
        default: Any = None,
        **kwargs: Any,
    ) -> Any:
        """Await a method, returning ``default`` when the host lacks it.

        For optional capabilities. A required capability should use :meth:`call`
        so its absence surfaces instead of silently yielding a default.
        """
        try:
            bound = self._resolve(method)
        except MissingCapability:
            logger.debug("factory repository: optional capability absent: %s", method)
            return default
        return await bound(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        """Expose declared domain methods as attributes for ergonomic use.

        ``repo.save_strategy_factory_run(run)`` reads better than
        ``repo.call("save_strategy_factory_run", run)`` and keeps existing
        duck-typed call sites working when a repository is substituted for a raw
        connection. Undeclared names still fail loudly.
        """
        if name.startswith("_"):
            raise AttributeError(name)
        return self._resolve(name)


def build_factory_repository(connection: Any) -> FactoryRepository:
    """Construct a repository facade over ``connection``."""
    return FactoryRepository(connection)


def factory_domain_methods() -> tuple[str, ...]:
    """The declared factory-domain surface."""
    return tuple(FACTORY_DOMAIN_REPOSITORY_METHODS)


def assert_factory_domain_ready(connection: Any, *, required: Iterable[str] | None = None) -> None:
    """Raise unless ``connection`` implements the required factory-domain surface.

    Intended for preflight: a missing provider should be reported before a cycle
    starts, not discovered midway through one.
    """
    repository = FactoryRepository(connection)
    names = tuple(required) if required is not None else repository.domain_methods
    missing = sorted(name for name in names if not repository.supports(name))
    if missing:
        raise FactoryRepositoryError(
            "connection is missing factory-domain capabilities: " + ", ".join(missing)
        )


__all__ = [
    "FactoryRepository",
    "SQLiteFactoryRepository",
    "register_factory_repository",
    "FactoryRepositoryError",
    "MissingCapability",
    "assert_factory_domain_ready",
    "build_factory_repository",
    "factory_domain_methods",
]
