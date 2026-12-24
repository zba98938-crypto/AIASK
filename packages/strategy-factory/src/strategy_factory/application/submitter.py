"""Supported entry point for batch and replay submission."""

from __future__ import annotations

from typing import Any, Optional

from ..contracts.dependencies import RuntimeProviders
from ..contracts.factory import (
    FactorPoolGateway,
    IncubationGateway,
    RiskGateway,
    ValidationGateway,
)
from ..infrastructure.factory_repository import FactoryRepository
from ..infrastructure.runtime_adapters import RiskGatewayImpl, ValidationGatewayImpl
from . import submission_gate
from .services.lifecycle_coordinator import StrategyLifecycleCoordinator
from .submission.batch import submit_batch
from .submission.coordinator import SubmissionCoordinator
from .submission.diagnostics import DiagnosticAdmission
from .submission.feedback import FactorFeedback
from .submission.identity import CandidateIdentity
from .submission.lifecycle import SubmissionLifecycle
from .submission.lifecycle_actions import ObservationActions
from .submission.persistence import StrategyUpsertService
from .submission.quality import SubmissionQuality
from .submission.recording import ExperimentRecorder
from .submission.replay import replay
from .submission.reporting import SubmissionReport


class StrategySubmitter:
    """Compose submission services without exposing the whole facade to any stage."""

    def __init__(
        self,
        *,
        validation_gateway: ValidationGateway | None = None,
        risk_gateway: RiskGateway | None = None,
        incubation_gateway: IncubationGateway | None = None,
        factor_pool_gateway: FactorPoolGateway | None = None,
        providers: RuntimeProviders | None = None,
    ):
        self.providers = providers if providers is not None else RuntimeProviders()
        if validation_gateway is None:
            validation_gateway = ValidationGatewayImpl(self.providers.validation_runner)
        if risk_gateway is None:
            risk_gateway = RiskGatewayImpl(self.providers.risk_runner)
        self.quality = SubmissionQuality(
            validation=validation_gateway,
            risk=risk_gateway,
            gate_runner=submission_gate.run_submission_quality_gate,
        )
        self.recording = ExperimentRecorder()
        actions = ObservationActions(providers=self.providers, gateway=incubation_gateway)
        self.lifecycle = SubmissionLifecycle(
            StrategyLifecycleCoordinator(actions, providers=self.providers),
            self.recording,
        )
        self.feedback = FactorFeedback(providers=self.providers, gateway=factor_pool_gateway)
        self.persistence = StrategyUpsertService()

    def _coordinator(self, db, *, persistence: StrategyUpsertService) -> SubmissionCoordinator:
        return SubmissionCoordinator(
            repository=FactoryRepository(db),
            identity=CandidateIdentity(),
            quality=self.quality,
            persistence=persistence,
            lifecycle=self.lifecycle,
            recording=self.recording,
            reporting=SubmissionReport(),
            feedback=self.feedback,
            diagnostics=DiagnosticAdmission(),
        )

    async def submit(self, candidates: list[dict], snapshot: dict, db, *, read_only: bool = False) -> dict:
        # A separate failure queue and diagnostic budget are scoped to each batch.
        coordinator = self._coordinator(db, persistence=StrategyUpsertService())
        try:
            return await submit_batch(coordinator, candidates, snapshot, read_only=read_only)
        finally:
            # Successful reports consume their own failures. A cancelled or failed
            # batch has no result, so retain its undelivered entries for callers.
            self.persistence.recover_failures(coordinator.persistence)

    async def _submit_one(self, candidate: dict, snapshot: dict, db, *, read_only: bool = False) -> dict:
        coordinator = self._coordinator(db, persistence=self.persistence)
        return await coordinator.execute(candidate, snapshot, read_only=read_only)

    def drain_persistence_dlq(self) -> list[dict]:
        return self.persistence.drain_failures()

    async def replay_existing_submission(
        self,
        strategy: dict,
        snapshot: dict,
        db,
        *,
        validation_report: Optional[dict] = None,
        risk_report: Optional[dict] = None,
        backtest_metrics: Optional[dict] = None,
        latest_report: Optional[dict] = None,
        read_only: bool = False,
    ) -> dict[str, Any]:
        return await replay(
            strategy,
            snapshot,
            db,
            validation_report=validation_report,
            risk_report=risk_report,
            backtest_metrics=backtest_metrics,
            latest_report=latest_report,
            read_only=read_only,
            quality=self.quality,
            lifecycle=self.lifecycle,
            persistence=self.persistence,
            recording=self.recording,
        )
