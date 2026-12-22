"""AKShare implementation of the public Strategy Factory incubation protocol."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time, timezone
from typing import Any

from strategy_factory.api.incubation import (
    IncubationPredictionService,
    IncubationRuntimeSupport,
    summarize_intake,
)

from ..services.incubation_factory.accelerator import IncubationAccelerator
from ..services.incubation_factory.alert_monitor import AlertMonitor
from ..services.incubation_factory.cohorts import IncubationCohortService
from ..services.incubation_factory.execution_audit import ExecutionAuditService
from ..services.incubation_factory.feedback_writer import FeedbackWriter
from ..services.incubation_factory.forward_verifier import ForwardVerifier
from ..services.incubation_factory.hit_rate_reporter import HitRateReporter
from ..services.incubation_factory.horizon_scorer import HorizonScorer
from ..services.incubation_factory.intake import IncubationIntake
from ..services.incubation_factory.metrics_recorder import MetricsRecorder
from ..services.incubation_factory.paper_runtime import PaperRuntime
from ..services.incubation_factory.positions import PaperPositionService
from ..services.incubation_factory.settlement import PaperSettlementService
from ..services.incubation_factory.signal_generator import SignalGenerator
from ..services.incubation_factory.store import IncubationStore
from ..services.incubation_factory.trade_prediction_verifier import TradePredictionDailyVerifier

Row = dict[str, Any]


class AKShareIncubationProvider(IncubationRuntimeSupport):
    """Construct host services once. The factory orchestrator owns cycle ordering."""

    def __init__(
        self,
        *,
        run_time: time | None = None,
        dry_run: bool = False,
        auto_apply_review: bool = True,
        owns_paper_trading: bool | None = None,
        db_provider: Callable[[], Any] | None = None,
    ):
        self.run_time = run_time or time(18, 30)
        self.dry_run = dry_run
        self.auto_apply_review = auto_apply_review
        self.store = IncubationStore(db_provider)
        self.paper_runtime = PaperRuntime(dry_run=dry_run, owns_paper_trading=owns_paper_trading)
        self.owns_paper_trading = self.paper_runtime.owned
        self.cohorts = IncubationCohortService(dry_run=dry_run, auto_apply_review=auto_apply_review)
        self.settlement = PaperSettlementService(dry_run=dry_run)
        self.positions = PaperPositionService(dry_run=dry_run)
        self.audit = ExecutionAuditService(dry_run=dry_run)
        self.predictions = IncubationPredictionService()
        self.intake = IncubationIntake()
        self.signal_generator = SignalGenerator()
        self.forward_verifier = ForwardVerifier()
        self.metrics_recorder = MetricsRecorder()
        self.reporter = HitRateReporter()
        self.feedback_writer = FeedbackWriter()
        self.verifier = TradePredictionDailyVerifier()
        self.scorer = HorizonScorer()
        self.accelerator = IncubationAccelerator()
        self.alert_monitor = AlertMonitor()
        self._run_count = 0
        self._error_count = 0
        self._last_run_at: str | None = None
        self._last_status: str | None = None

    async def get_db(self) -> Any:
        return await self.store.get_db()

    async def get_read_only_db(self) -> Any:
        return await self.store.get_read_only_db()

    async def start_paper_runtime(self) -> None:
        await self.paper_runtime.start()

    async def stop_paper_runtime(self) -> None:
        await self.paper_runtime.stop()

    async def scan_and_accept_strategies(self, db: Any) -> Row:
        return summarize_intake(await self.intake.scan_and_accept(db))

    async def run_recompile_remediation(self, db: Any) -> Row:
        return await self.cohorts.recompile(db)

    async def list_incubating_strategies(self, db: Any, limit: int = 200) -> list[Row]:
        return await self.cohorts.incubating(db, limit=limit)

    async def list_paper_observation_strategies(self, db: Any, limit: int | None = None) -> list[Row]:
        return await self.cohorts.paper(db, limit=limit)

    async def list_diagnostic_observation_strategies(self, db: Any, limit: int | None = None) -> list[Row]:
        return await self.cohorts.diagnostic(db, limit=limit)

    async def generate_signals(self, db: Any, strategy: Row) -> Row:
        return await self.signal_generator.generate(db, strategy)

    async def verify_forward_returns(self, db: Any, strategy: Row) -> Row:
        return await self.forward_verifier.verify(db, strategy)

    async def record_metrics(self, db: Any, strategy: Row, verification: Row) -> Row:
        result = await self.metrics_recorder.record(db, strategy, verification)
        if result is None:
            raise RuntimeError("incubation_metric_write_failed: no saved record")
        return result

    async def run_pipeline(self, db: Any, strategies: list[Row]) -> Row:
        return await self.cohorts.run_pipeline(db, strategies=strategies)

    async def generate_hit_rate_report(
        self, db: Any, strategies: list[Row],
        verifications: dict[str, Row], pipeline_result: Row,
        *, trade_prediction_result: Row, report_date: Any = None, persist: bool = True,
    ) -> Row:
        return await self.reporter.generate(
            db, strategies, verifications, pipeline_result,
            trade_prediction_result=trade_prediction_result, report_date=report_date,
            persist=persist and not self.dry_run,
        )

    async def write_feedback(self, db: Any, report: Row) -> Row:
        return await self.feedback_writer.write(db, report)

    async def settle_strategy_orders(self, db: Any, strategy: Row, signal_result: Row) -> Row:
        return await self.settlement.settle(db, strategy, signal_result=signal_result)

    async def cleanup_rejected_positions(self, db: Any) -> Row:
        return await self.positions.close_rejected(db)

    async def close_stale_paper_positions(self, db: Any, strategies: list[Row]) -> Row:
        return await self.positions.close_stale(db, strategies=strategies)

    async def run_execution_audit_acceptance(self, db: Any, strategies: list[Row]) -> Row:
        return await self.audit.evaluate(db, strategies=strategies)

    async def verify_trade_predictions(self, db: Any) -> Row:
        return await self.verifier.verify_pending(db)

    async def write_daily_predictions(self, db: Any, strategy: Row, signal_result: Row) -> Row:
        return await self.predictions.write_daily_predictions(db, strategy, signal_result)

    async def score_horizon_predictions(self, db: Any) -> Row:
        return await self.scorer.verify_pending(db, persist=not self.dry_run)

    async def run_calibration(self, db: Any) -> Row:
        from ..services.incubation_factory.calibration import CalibrationService, Observation
        from ..services.incubation_factory.directional_scorecard import load_scored_predictions

        predictions = await load_scored_predictions(db)
        observations = [
            Observation(
                as_of=item.as_of,
                horizon=item.horizon or 1,
                confidence=float(item.confidence),
                hit=bool(item.direction_hit),
            )
            for item in predictions
            if item.as_of is not None and item.direction_hit is not None and item.confidence is not None
        ]
        result = await CalibrationService().try_fit(db, observations=observations, family="default")
        result.setdefault("n_observations", len(observations))
        return result

    async def evaluate_selective_gate(self, db: Any, *, signal_date: Any) -> Row:
        return await self.predictions.evaluate_selective_gate(db, signal_date=signal_date)

    async def run_accelerator(self, db: Any, strategies: list[Row], verifications: dict[str, Row]) -> Row:
        return await self.accelerator.evaluate_batch(db, strategies, verifications)

    async def monitor_alerts(self, db: Any) -> Row:
        return await self.alert_monitor.check(db)

    def record_cycle_result(self, result: Row) -> None:
        self._run_count += 1
        self._last_status = result.get("status")
        self._error_count += int(self._last_status in {"failed", "partial"})
        self._last_run_at = result.get("start_time") or datetime.now(timezone.utc).isoformat()

    def status(self) -> Row:
        return {
            "available": True, "runtime_type": type(self).__name__, "orchestrator_ready": True,
            "run_time": str(self.run_time), "dry_run": self.dry_run,
            "owns_paper_trading": self.owns_paper_trading,
            "run_count": self._run_count, "error_count": self._error_count,
            "last_run_at": self._last_run_at, "last_result_status": self._last_status,
        }
