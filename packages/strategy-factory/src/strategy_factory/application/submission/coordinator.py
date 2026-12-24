"""Coordinate one candidate without callbacks to a submitter instance."""

from __future__ import annotations

from dataclasses import dataclass

from ...contracts.submission import (
    SubmissionContext,
    SubmissionDecision,
    SubmissionExecutionOptions,
    SubmissionOutcome,
)
from ...infrastructure.factory_repository import FactoryRepository
from .._runtime_toggles import (
    strategy_factory_gate3_record_only_enabled as _gate3_record_only_enabled,
)
from .diagnostics import DiagnosticAdmission
from .feedback import FactorFeedback
from .identity import CandidateIdentity
from .lifecycle import SubmissionLifecycle
from .persistence import StrategyUpsertService
from .quality import SubmissionQuality
from .recording import ExperimentRecorder
from .reporting import SubmissionReport


@dataclass(slots=True, kw_only=True)
class SubmissionCoordinator:
    """Run one batch against one repository. Preview and audit paths cannot promote."""

    repository: FactoryRepository
    identity: CandidateIdentity
    quality: SubmissionQuality
    persistence: StrategyUpsertService
    lifecycle: SubmissionLifecycle
    recording: ExperimentRecorder
    reporting: SubmissionReport
    feedback: FactorFeedback
    diagnostics: DiagnosticAdmission

    async def execute(self, candidate: dict, snapshot: dict, *, read_only: bool = False) -> dict:
        db = self.repository.connection
        options = SubmissionExecutionOptions(
            read_only=read_only,
            record_only=bool(_gate3_record_only_enabled()),
        )
        context = await self.identity.prepare(candidate, snapshot, db, options=options)
        decision = await self.quality.resolve(context, db, self.diagnostics)
        if options.record_only:
            outcome = await self._audit(context, decision)
        else:
            outcome = await self._apply(context, decision)
        result = self.reporting.build(context, decision, outcome)
        await self.persistence.save_quality_report(
            db,
            context.strategy_id,
            decision.quality_report,
            options=options,
        )
        return result

    async def _audit(self, context: SubmissionContext, decision: SubmissionDecision) -> SubmissionOutcome:
        post_gate = await self.recording.record_only(
            self.repository.connection,
            strategy_id=context.strategy_id,
            name=context.name,
            snapshot=context.snapshot,
            candidate=decision.candidate,
            gate=decision.gate,
            quality_report=decision.quality_report,
            validation_report=decision.validation_report,
            risk_report=decision.risk_report,
            metrics=context.metrics,
            submission_action=decision.action,
            submission_lane=decision.lane,
            final_status=decision.final_status,
            read_only=context.options.read_only,
        )
        return SubmissionOutcome(
            post_gate=post_gate,
            multiple_testing_registry=dict(decision.gate.get("multiple_testing_registry") or {}),
            registry_record_id=None,
            factor_performance={"reported": False, "skipped": True, "reason": "gate3_record_only"},
        )

    async def _apply(self, context: SubmissionContext, decision: SubmissionDecision) -> SubmissionOutcome:
        db = self.repository.connection
        await self.persistence.persist_candidate(
            repository=self.repository,
            strategy_id=context.strategy_id,
            candidate=decision.candidate,
            data=decision.data,
            metrics=context.metrics,
            validation_report=decision.validation_report,
            risk_report=decision.risk_report,
            gate=decision.gate,
            refresh_existing=context.refresh_existing,
            read_only=context.options.read_only,
            source=context.options.source,
        )
        common = dict(
            strategy_id=context.strategy_id,
            name=context.name,
            candidate=decision.candidate,
            gate=decision.gate,
            quality_report=decision.quality_report,
            backtest_metrics=context.metrics,
            snapshot=context.snapshot,
            validation_report=decision.validation_report,
            risk_report=decision.risk_report,
            db=db,
            submission_lane=decision.lane,
            submission_action=decision.action,
            options=context.options,
        )
        registry = dict(decision.gate.get("multiple_testing_registry") or {})
        record_id = None
        if context.refresh_existing:
            post_gate = await self.lifecycle.handle_existing_refresh(
                **common,
                existing_status=context.existing_status,
            )
        else:
            post_gate = await self.lifecycle.handle_new_candidate(**common, data=decision.data)
            if not context.options.read_only:
                registry, record_id = await self.recording.record_new_strategy(context, decision, post_gate, db)
        if not context.options.read_only:
            await self.recording.record_candidate_evidence(
                db,
                candidate=decision.candidate,
                strategy_id=context.strategy_id,
            )
        performance = await self.feedback.report(
            candidate=decision.candidate,
            strategy_id=context.strategy_id,
            metrics=context.metrics,
            validation_report=decision.validation_report,
            gate=decision.gate,
            read_only=context.options.read_only,
        )
        return SubmissionOutcome(
            post_gate=post_gate,
            multiple_testing_registry=registry,
            registry_record_id=record_id,
            factor_performance=performance,
        )
