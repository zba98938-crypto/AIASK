"""Compatibility entry point for the factory-owned incubation runtime."""
from __future__ import annotations

from datetime import time
from typing import TYPE_CHECKING, Any

from .cohorts import IncubationCohortService
from .positions import PaperPositionService
from .store import IncubationStore

if TYPE_CHECKING:
    from ...adapters.incubation import AKShareIncubationProvider

DEFAULT_RUN_TIME = time(18, 30)
STRATEGY_TIMEOUT_SEC = 30
BATCH_TIMEOUT_SEC = 600
ERROR_BACKOFF_SEC = 300
HEARTBEAT_INTERVAL_SEC = 3600


class IncubationFactoryRunner:
    """Keep the existing one-shot, daemon and maintenance entry points."""

    def __init__(
        self,
        *,
        run_time: time = DEFAULT_RUN_TIME,
        dry_run: bool = False,
        auto_apply_review: bool = True,
        owns_paper_trading: bool | None = None,
    ):
        # Imported lazily so loading a single service never initializes a host.
        from ...adapters.incubation import AKShareIncubationProvider

        self.provider = AKShareIncubationProvider(
            run_time=run_time,
            dry_run=dry_run,
            auto_apply_review=auto_apply_review,
            owns_paper_trading=owns_paper_trading,
        )
        self.run_time = self.provider.run_time
        self.dry_run = self.provider.dry_run
        self.auto_apply_review = self.provider.auto_apply_review
        self.owns_paper_trading = self.provider.owns_paper_trading

        # Existing maintenance commands call these services individually. They
        # must never be scheduled as a second pass over a completed cycle.
        self._list_incubating = self.provider.cohorts.incubating
        self._list_paper_observation = self.provider.cohorts.paper
        self._list_diagnostic_observation = self.provider.cohorts.diagnostic
        self._record_diagnostic_processed_event = self.provider.cohorts.record_diagnostic_processed
        self._run_recompile_remediation = self.provider.cohorts.recompile
        self._settle_strategy_orders = self.provider.settlement.settle
        self._run_signal_only_paper_execution_backlog = self.provider.settlement.process_backlog
        self._run_exit_signal_paper_execution = self.provider.settlement.process_exit_signals
        self._run_stale_paper_position_closure = self.provider.positions.close_stale
        self._run_rejected_strategy_position_cleanup = self.provider.positions.close_rejected
        self._run_native_execution_evidence_backfill = self.provider.audit.backfill_native_evidence
        self._run_execution_audit_acceptance = self.provider.audit.evaluate
        self._run_execution_audit_remediation = self.provider.audit.remediate
        self._start_paper_trading_daemons = self.provider.start_paper_runtime
        self._stop_paper_trading_daemons = self.provider.stop_paper_runtime

    _strategy_max_holding_days = staticmethod(PaperPositionService.max_holding_days)

    async def _get_read_only_db(self) -> Any:
        return await IncubationStore().get_read_only_db()

    async def _run_pipeline(self, db: Any, *, strategies=None) -> dict[str, Any]:
        cohorts = IncubationCohortService(dry_run=self.dry_run, auto_apply_review=self.auto_apply_review)
        return await cohorts.run_pipeline(db, strategies=strategies)

    def as_incubation_support(self) -> AKShareIncubationProvider:
        return self.provider

    def _runtime(self):
        from strategy_factory.api.incubation import build_incubation_runtime

        return build_incubation_runtime(
            run_time=self.run_time, dry_run=self.dry_run,
            auto_apply_review=self.auto_apply_review, owns_paper_trading=self.owns_paper_trading,
            support=self.provider,
        )

    async def run_once(self) -> dict[str, Any]:
        return await self._runtime().run_once()

    async def run_daemon(self) -> None:
        await self._runtime().run_daemon()

    def status(self) -> dict[str, Any]:
        current = self.provider.status()
        return {key: current[key] for key in (
            "run_time", "dry_run", "run_count", "error_count", "last_run_at", "last_result_status",
        )}


_runner: IncubationFactoryRunner | None = None


def get_incubation_factory_runner() -> IncubationFactoryRunner:
    global _runner
    if _runner is None:
        _runner = IncubationFactoryRunner()
    return _runner
