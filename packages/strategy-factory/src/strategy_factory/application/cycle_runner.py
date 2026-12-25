"""Single-cycle strategy factory runner."""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Awaitable, Callable

from .cycle.candidates import check_eliminations, generate_candidates, screen_and_submit
from .cycle.evidence import certify_candidates
from .cycle.outcome import finish_failure, finish_skipped, finish_success
from .factory_execution import (
    DEFAULT_FACTORY_EXECUTION_MODE,
    FACTORY_ENGINE_VERSION,
    FactoryExecutionMode,
    build_artifact_refs,
    build_run_artifacts,
    build_run_header,
    is_shadow_readonly,
)
from .candidate_archive import (
    CANDIDATE_RECORDING_VERSION,
    recording_artifact,
    write_candidate_archive,
)
from ..contracts.governance_plane_contract import build_governance_plane_artifact
from .research.runner import ResearchPlaneRunner, ResearchServices
from .services.candidate_pipeline import CandidateServices
from .cycle_pipeline import FactoryCyclePipeline, FactoryStageResult as FactoryStageResult
from .cycle.snapshot import _build_warmup_error_topn as _build_warmup_error_topn, collect_snapshot, warmup
from .cycle.state import CycleState
from .run_models import summarize_stage_results
from .services.readiness_service import ReadinessService
from ..domain.constants import is_factory_runtime_enabled
from .cycle.planes import apply_governance_plane_summary, apply_research_plane_summary
from .cycle.readiness import (
    assess_readiness, mark_readiness_denied, mark_runtime_disabled, resolve_readiness_stage_status,
)
from .cycle.research import (
    attach_research_artifact, factor_refresh_snapshot as factor_refresh_snapshot, run_factor_research,
)

logger = logging.getLogger(__name__)

FactoryRunResult = dict[str, Any]


@dataclass(slots=True)
class FactoryRunContext:
    db: Any
    factory_pkg: Any
    runtime_adapters: Any
    start: datetime
    trace_id: str
    run_id: str
    execution_mode: str = DEFAULT_FACTORY_EXECUTION_MODE.value
    engine_version: str = FACTORY_ENGINE_VERSION
    parity_role: str = "primary"
    read_only: bool = False
    target_codes: list[str] = field(default_factory=list)
    family_gate_feedback: dict[str, Any] = field(default_factory=dict)

    def begin_cycle(self) -> CycleState:
        """Start a fresh set of stage results even if this context is reused."""
        return CycleState(context=self, results={
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "started_at": self.start.isoformat(),
            "status": "running",
            "execution_mode": self.execution_mode,
            "engine_version": self.engine_version,
            "summary": {},
            "stages": {},
        })


def _not_cancelled() -> None:
    pass


@dataclass(slots=True, frozen=True, kw_only=True)
class FactoryCycleDependencies:
    """Only the capabilities needed during a single run, with no scheduler callbacks."""

    now: Callable[[], datetime]
    collector: Callable[[Any], Any]
    candidates: CandidateServices
    research: ResearchServices
    factor_gateway: Any
    readiness: ReadinessService = field(default_factory=ReadinessService)
    warmup: Callable[[], Awaitable[dict[str, Any]]] | None = None
    check_cancelled: Callable[[], None] = _not_cancelled


@dataclass(slots=True)
class FactoryCycleOutcome:
    result: FactoryRunResult
    persistence_failures: list[dict[str, Any]] = field(default_factory=list)


class FactoryCycleRunner:
    """Runs one strategy factory cycle without owning scheduling state."""

    def __init__(self, dependencies: FactoryCycleDependencies, context: FactoryRunContext):
        if context.execution_mode == FactoryExecutionMode.STOCK_FIRST_OBSERVE_SHADOW:
            context = replace(context, read_only=True, parity_role="shadow")
        # Enforce the request's write boundary even when a caller reuses
        # dependencies originally assembled for a primary cycle.
        if context.read_only:
            tasks = dependencies.research.tasks
            dependencies = replace(
                dependencies,
                candidates=replace(dependencies.candidates, task_board=None),
                research=replace(
                    dependencies.research,
                    tasks=replace(tasks, read_only=True) if tasks is not None else None,
                    read_only=True,
                ),
            )
        self._dependencies = dependencies
        self._context = context
        self._readiness_service = dependencies.readiness
        self._research_runner = ResearchPlaneRunner(dependencies.research, context.factory_pkg)

    async def run(self) -> FactoryCycleOutcome:
        self._dependencies.check_cancelled()
        pipeline = FactoryCyclePipeline(self._context, self._dependencies.now)
        return await pipeline.run(self._run_stages)

    async def _build_factor_research_artifact(self, factor_gateway, db, snapshot: dict[str, Any]) -> dict[str, Any]:
        return await self._research_runner.build_factor_research_artifact(
            factor_gateway,
            db,
            snapshot,
        )

    def _build_factory_readiness(
        self,
        snapshot: dict[str, Any],
        factor_research: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return self._readiness_service.evaluate(snapshot, factor_research)

    _resolve_readiness_stage_status = staticmethod(resolve_readiness_stage_status)

    async def _persist_enriched_snapshot(self, db, snapshot: dict[str, Any]) -> dict[str, Any] | None:
        if bool(self._context.read_only):
            return None
        method = getattr(db, "save_daily_snapshot", None)
        if not callable(method):
            return None
        try:
            result = method(
                snapshot.get("date") or self._dependencies.now().date(),
                snapshot,
            )
            if inspect.isawaitable(result):
                await result
            return None
        except Exception as exc:
            logger.warning("StrategyFactory: enriched snapshot persistence failed: %s", exc)
            return {
                "operation": "save_daily_snapshot",
                "stage": "collect",
                "error_type": exc.__class__.__name__,
                "error": str(exc),
            }

    def _build_research_plane(
        self,
        *,
        snapshot: dict[str, Any],
        readiness: dict[str, Any] | None = None,
        autonomy_stage: dict[str, Any] | None = None,
        candidates: list[dict[str, Any]] | None = None,
        experiments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return self._research_runner.build_research_plane(
            snapshot=snapshot,
            readiness=readiness,
            autonomy_stage=autonomy_stage,
            candidates=candidates,
            experiments=experiments,
        )

    def _attach_result_contracts(self, results: FactoryRunResult) -> FactoryRunResult:
        run_header = build_run_header(
            run_id=self._context.run_id,
            trace_id=self._context.trace_id,
            started_at=str(results.get("started_at") or self._context.start.isoformat()),
            execution_mode=self._context.execution_mode,
            engine_version=self._context.engine_version,
            parity_role=self._context.parity_role,
            read_only=self._context.read_only,
        )
        artifacts = build_run_artifacts(results)
        stage_results = summarize_stage_results(dict(results.get("stages") or {}))
        summary = dict(results.get("summary") or {})
        summary.setdefault("execution_mode", run_header.get("execution_mode"))
        summary.setdefault("engine_version", run_header.get("engine_version"))
        summary.setdefault("read_only", run_header.get("read_only"))
        recording = dict(results.get("candidate_recording") or {})
        if recording:
            summary["candidate_recording_complete"] = bool(recording.get("complete"))
            summary["recorded_candidate_count"] = int(
                (recording.get("generated") or {}).get("candidate_count") or 0
            )
        results["run_header"] = run_header
        results["execution_mode"] = run_header.get("execution_mode")
        results["engine_version"] = run_header.get("engine_version")
        results["summary"] = summary
        results["stage_results"] = stage_results
        results["artifacts"] = artifacts
        results["artifact_refs"] = build_artifact_refs(artifacts)
        results.setdefault("parity_result", {})
        return results

    async def _record_candidates(
        self,
        results: FactoryRunResult,
        persistence_failures: list[dict[str, Any]],
        *,
        phase: str,
        payload: dict[str, Any],
    ) -> None:
        if self._context.read_only or is_shadow_readonly(self._context.execution_mode):
            return
        recording = results.setdefault("candidate_recording", {
            "contract_version": CANDIDATE_RECORDING_VERSION,
            "storage_mode": "external_gzip_json",
            "complete": False,
        })
        operation = "write_candidate_archive"
        try:
            if phase == "evaluated" and len(payload.get("candidates") or []) != int(
                (recording.get("generated") or {}).get("candidate_count") or 0
            ):
                raise ValueError("candidate_recording_count_mismatch")
            reference = await asyncio.to_thread(
                write_candidate_archive, self._context.run_id, phase, payload,
            )
            recording[phase] = reference
            # A generated checkpoint survives a later pipeline failure. Only
            # the evaluated checkpoint claims all processing has completed.
            recording["complete"] = phase == "evaluated"
            method = getattr(self._context.db, "save_strategy_factory_run_artifact", None)
            if callable(method):
                operation = "save_strategy_factory_run_artifact:candidate_recording"
                pending = method({
                    **recording_artifact(recording),
                    "run_id": self._context.run_id,
                })
                if inspect.isawaitable(pending):
                    await pending
        except Exception as exc:
            recording["complete"] = False
            recording["failed_phase"] = phase
            recording["error"] = str(exc)
            persistence_failures.append({
                "operation": operation,
                "stage": "candidate_recording",
                "phase": phase,
                "error_type": exc.__class__.__name__,
                "error": str(exc),
            })
            raise

    @staticmethod
    def _build_governance_plane(
        *,
        quality_gate_report: dict[str, Any] | None = None,
        backtest_report: dict[str, Any] | None = None,
        dedup_report: dict[str, Any] | None = None,
        submit_result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return build_governance_plane_artifact(
            quality_gate_report=quality_gate_report,
            backtest_report=backtest_report,
            dedup_report=dedup_report,
            submit_result=submit_result,
        )

    _apply_research_plane_summary = staticmethod(apply_research_plane_summary)
    _apply_governance_plane_summary = staticmethod(apply_governance_plane_summary)

    async def _run_stages(self) -> FactoryCycleOutcome:
        services = self._dependencies
        state = self._context.begin_cycle()
        results = state.results
        logger.info("StrategyFactory: starting daily cycle")

        if not is_factory_runtime_enabled():
            mark_runtime_disabled(state, services.now)
            results["governance_plane"] = self._build_governance_plane()
            finish_skipped(state)
            return FactoryCycleOutcome(self._attach_result_contracts(results), state.persistence_failures)

        try:
            await warmup(state, services.warmup)
            await collect_snapshot(state, services.collector, services.check_cancelled)
            await run_factor_research(state, services.factor_gateway, self._build_factor_research_artifact)
            readiness = assess_readiness(state, self._build_factory_readiness, self._resolve_readiness_stage_status)
            research_plane = self._build_research_plane(snapshot=state.snapshot, readiness=readiness)
            results["research_plane"] = research_plane
            results["governance_plane"] = self._build_governance_plane()
            attach_research_artifact(results, research_plane)
            failure = await self._persist_enriched_snapshot(state.context.db, state.snapshot)
            if failure is not None:
                state.persistence_failures.append(failure)

            if not bool(readiness.get("can_proceed")):
                mark_readiness_denied(state, readiness, services.now)
                finish_skipped(state, readiness)
                return FactoryCycleOutcome(self._attach_result_contracts(results), state.persistence_failures)

            generated = await generate_candidates(
                state, readiness, self._research_runner.run_generation, self._record_candidates, self._build_research_plane,
            )
            evaluated = await screen_and_submit(
                state, generated.candidates, services.candidates, services.check_cancelled, self._record_candidates,
            )
            certify_candidates(state, generated.candidates, services.now)
            eliminated = await check_eliminations(state, services.check_cancelled)
            finish_success(state, generated, evaluated, eliminated, services.now)
        except Exception as exc:
            finish_failure(state, exc, services.now)

        return FactoryCycleOutcome(self._attach_result_contracts(results), state.persistence_failures)


__all__ = [
    "FactoryCycleDependencies",
    "FactoryCycleOutcome",
    "FactoryCyclePipeline",
    "FactoryCycleRunner",
    "FactoryRunContext",
    "FactoryRunResult",
    "FactoryStageResult",
]
