"""Single-cycle strategy factory runner."""


from __future__ import annotations

import asyncio
import logging
import inspect
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Awaitable, Callable

from .services.cycle_artifacts import (
    aggregate_vector_submission_metrics, apply_run_audit, with_stage_meta,
)
from .services.cycle_audit import (
    aggregate_backtest_audit_metrics, aggregate_submission_audit_metrics, build_layered_run_summary,
)

from ._cycle_success_summary import build_success_run_summary
from .factory_market_views import build_research_window_status
from .factory_execution import (
    DEFAULT_FACTORY_EXECUTION_MODE,
    FACTORY_ENGINE_VERSION,
    FactoryExecutionMode,
    build_artifact_refs,
    build_run_artifacts,
    build_run_header,
    is_shadow_readonly,
)
from .compact_contracts import compact_backtest_report, compact_quality_gate_report
from .candidate_archive import (
    CANDIDATE_RECORDING_VERSION,
    recording_artifact,
    write_candidate_archive,
)
from ..contracts.governance_plane_contract import build_governance_plane_artifact
from .tradeability_gate import build_a_share_tradeability_profile, build_tradeability_certificate
from .research.runner import ResearchPlaneRunner, ResearchServices
from .services.candidate_pipeline import CandidatePipeline, CandidateServices
from .cycle_pipeline import FactoryCyclePipeline, FactoryStageResult as FactoryStageResult
from .cycle.snapshot import _build_warmup_error_topn as _build_warmup_error_topn, collect_snapshot, warmup
from .cycle.state import CycleState
from .run_models import FactoryRunStatus, StageStatus, summarize_stage_results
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
        db = self._context.db
        factory_pkg = self._context.factory_pkg
        start = self._context.start
        trace_id = self._context.trace_id
        state = self._context.begin_cycle()
        results = state.results
        persistence_failures = state.persistence_failures

        logger.info("StrategyFactory: starting daily cycle")

        if not is_factory_runtime_enabled():
            mark_runtime_disabled(state, services.now)
            governance_plane = self._build_governance_plane()
            results["governance_plane"] = governance_plane
            results["summary"] = self._apply_governance_plane_summary(
                results["summary"],
                governance_plane,
            )
            results["summary"].update(build_layered_run_summary(results["summary"], None))
            apply_run_audit(results, persistence_failures=persistence_failures)
            return FactoryCycleOutcome(self._attach_result_contracts(results), persistence_failures)

        try:
            await warmup(state, services.warmup)
            await collect_snapshot(state, services.collector, services.check_cancelled)
            snapshot = state.snapshot
            read_options = state.read_options

            await run_factor_research(state, services.factor_gateway, self._build_factor_research_artifact)
            readiness = assess_readiness(state, self._build_factory_readiness, self._resolve_readiness_stage_status)
            research_plane = self._build_research_plane(
                snapshot=snapshot,
                readiness=readiness,
            )
            results["research_plane"] = research_plane
            governance_plane = self._build_governance_plane()
            results["governance_plane"] = governance_plane
            attach_research_artifact(results, research_plane)
            snapshot_persist_failure = await self._persist_enriched_snapshot(db, snapshot)
            if snapshot_persist_failure is not None:
                persistence_failures.append(snapshot_persist_failure)

            if not bool(readiness.get("can_proceed")):
                mark_readiness_denied(state, readiness, services.now)
                results["summary"] = self._apply_research_plane_summary(
                    results["summary"],
                    research_plane,
                )
                results["summary"] = self._apply_governance_plane_summary(
                    results["summary"],
                    governance_plane,
                )
                results["summary"].update(build_layered_run_summary(results["summary"], None))
                logger.warning(
                    "StrategyFactory: run %s blocked by readiness controls: %s",
                    results.get("run_id"),
                    readiness.get("blockers"),
                )
                apply_run_audit(results, persistence_failures=persistence_failures)
                return FactoryCycleOutcome(self._attach_result_contracts(results), persistence_failures)

            generation = await self._research_runner.run_generation(db, snapshot)
            candidates = list(generation.generated_candidates)
            await self._record_candidates(
                results, persistence_failures, phase="generated",
                payload={
                    "candidates": candidates,
                    "snapshot_date": snapshot.get("date"),
                    "execution_mode": self._context.execution_mode,
                    "trace_id": trace_id,
                },
            )
            spawn_report = dict(generation.local_spawn_report or {})
            results["stages"]["spawn"] = with_stage_meta(
                "spawn",
                trace_id,
                {"count": len(generation.local_candidates), **spawn_report},
                status=StageStatus.COMPLETED,
            )

            autonomy_stage = dict(generation.autonomy_stage or {"generated_count": 0})
            autonomy_experiments = list(generation.experiments or [])
            full_market_topn = dict(generation.full_market_topn or {})
            full_market_score_rows = [
                dict(item or {})
                for item in list(generation.full_market_score_rows or [])
                if isinstance(item, dict)
            ]
            if full_market_topn:
                results["full_market_topn"] = full_market_topn
            if full_market_score_rows:
                results["_full_market_score_rows"] = full_market_score_rows
            autonomy_stage_status = StageStatus.COMPLETED
            if generation.autonomy_error:
                autonomy_stage_status = StageStatus.FAILED
            else:
                external_llm_status = str(autonomy_stage.get("external_llm_status") or "").strip().lower()
                if external_llm_status == "failed":
                    autonomy_stage_status = StageStatus.FAILED
                elif external_llm_status in {"partial"} or int(autonomy_stage.get("persistence_failure_count") or 0) > 0:
                    autonomy_stage_status = StageStatus.PARTIAL
                elif external_llm_status == "skipped":
                    autonomy_stage_status = StageStatus.SKIPPED
            results["stages"]["autonomy"] = with_stage_meta(
                "autonomy",
                trace_id,
                autonomy_stage,
                status=autonomy_stage_status,
                ok=autonomy_stage_status != StageStatus.FAILED,
                hard_failure=autonomy_stage_status == StageStatus.FAILED,
                degraded=autonomy_stage_status == StageStatus.PARTIAL,
            )

            research_plane = self._build_research_plane(
                snapshot=snapshot,
                readiness=readiness,
                autonomy_stage=autonomy_stage,
                candidates=candidates,
                experiments=autonomy_experiments,
            )
            results["research_plane"] = research_plane
            attach_research_artifact(results, research_plane)
            if "autonomy" in results.get("stages", {}):
                results["stages"]["autonomy"]["research_plane_contract_version"] = (
                    research_plane.get("contract_version")
                )
                results["stages"]["autonomy"]["task_artifact"] = dict(
                    research_plane.get("task_artifact") or {}
                )
                results["stages"]["autonomy"]["candidate_artifact"] = dict(
                    research_plane.get("candidate_artifact") or {}
                )
                results["stages"]["autonomy"]["evidence_artifact"] = dict(
                    research_plane.get("evidence_artifact") or {}
                )

            services.check_cancelled()
            pipeline_run = await CandidatePipeline(factory_pkg, services.candidates).run(
                candidates,
                snapshot,
                db,
                read_only=bool(self._context.read_only),
                execution_mode=self._context.execution_mode,
            )
            await self._record_candidates(
                results, persistence_failures, phase="evaluated",
                payload=pipeline_run.candidate_recording_payload,
            )
            passed = list(pipeline_run.passed or [])
            unique = list(pipeline_run.unique or [])
            quality_gate_report = compact_quality_gate_report(pipeline_run.quality_gate_report or {})
            backtest_report = compact_backtest_report(pipeline_run.backtest_report or {})
            submit_result = dict(pipeline_run.submit_result or {})

            backtest_summary = backtest_report.get("summary") or {}
            results["stages"]["quality_gate"] = with_stage_meta(
                "quality_gate",
                trace_id,
                quality_gate_report,
                status=StageStatus.COMPLETED,
            )
            results["stages"]["backtest"] = with_stage_meta(
                "backtest",
                trace_id,
                {
                    "input_count": backtest_summary.get("input_count", len(candidates)),
                    "passed_count": backtest_summary.get("passed_count", len(passed)),
                    "failed_count": backtest_summary.get("failed_count", max(len(candidates) - len(passed), 0)),
                    **backtest_report,
                },
                status=StageStatus.COMPLETED,
            )
            results["stages"]["deduplicate"] = with_stage_meta(
                "deduplicate",
                trace_id,
                pipeline_run.deduplicator_report(),
                status=StageStatus.COMPLETED,
            )
            results["stages"]["submit"] = with_stage_meta(
                "submit",
                trace_id,
                submit_result,
                status=StageStatus.COMPLETED,
            )
            results["quality_gate"] = quality_gate_report
            results["gate_report"] = quality_gate_report
            results["backtest_report"] = backtest_report
            results["submit_result"] = submit_result
            results["governance_plane"] = dict(pipeline_run.governance_plane or {})

            # Legacy quality/backtest/submission gates remain candidate screens.
            # These certificates are separate and hash-bound; an LLM, legacy
            # backtest pass, or successful submission cannot grant certification.
            snapshot_binding = snapshot.get("tradeability_data_snapshot")
            if not isinstance(snapshot_binding, dict):
                snapshot_binding = {}
            tradeability_certificates: list[dict[str, Any]] = []
            raw_backtest_evidence_count = 0
            raw_paper_evidence_count = 0
            for candidate in candidates:
                if isinstance(candidate.get("tradeability_backtest_evidence"), dict):
                    raw_backtest_evidence_count += 1
                if isinstance(candidate.get("tradeability_paper_evidence"), dict):
                    raw_paper_evidence_count += 1
                profile = candidate.get("tradeability_profile")
                if not isinstance(profile, dict):
                    profile = build_a_share_tradeability_profile(candidate)
                certificate = build_tradeability_certificate(
                    candidate,
                    profile=profile,
                    data_snapshot=snapshot_binding,
                    backtest_evidence=(
                        candidate.get("tradeability_backtest_evidence")
                        if isinstance(candidate.get("tradeability_backtest_evidence"), dict)
                        else None
                    ),
                    paper_evidence=(
                        candidate.get("tradeability_paper_evidence")
                        if isinstance(candidate.get("tradeability_paper_evidence"), dict)
                        else None
                    ),
                    issued_at=services.now().isoformat(),
                )
                tradeability_certificates.append(certificate)
            results["tradeability_certificates"] = tradeability_certificates
            tradeability_status_counts: dict[str, int] = {}
            for certificate in tradeability_certificates:
                status = str(certificate.get("status") or "research_only")
                tradeability_status_counts[status] = tradeability_status_counts.get(status, 0) + 1
            results["tradeability_certification"] = {
                "certificate_count": len(tradeability_certificates),
                "status_counts": tradeability_status_counts,
                "reason_counts": {
                    reason: sum(
                        1
                        for certificate in tradeability_certificates
                        if reason in list(certificate.get("reason_codes") or [])
                    )
                    for reason in sorted(
                        {
                            reason
                            for certificate in tradeability_certificates
                            for reason in list(certificate.get("reason_codes") or [])
                        }
                    )
                },
                "raw_backtest_evidence_count": raw_backtest_evidence_count,
                "raw_paper_evidence_count": raw_paper_evidence_count,
                "data_snapshot_bound": bool(
                    snapshot_binding.get("snapshot_hash") or snapshot_binding.get("content_hash")
                ),
                "evidence_generation": "candidate_payload_only",
                "backtest_candidate_count": tradeability_status_counts.get("backtest_candidate", 0),
                "paper_trial_count": tradeability_status_counts.get("paper_trial", 0),
                "paper_validated_count": tradeability_status_counts.get("paper_validated", 0),
                "rejected_count": tradeability_status_counts.get("rejected", 0),
                "legacy_backtest_or_submission_pass_is_certification": False,
                "certificate_only_no_strategy_promotion": True,
                "live_trading_enabled": False,
            }

            services.check_cancelled()
            eliminator = factory_pkg.EliminationChecker()
            eliminated = await eliminator.check(db, snapshot.get("fg_level", "neutral"), **read_options)
            results["stages"]["elimination"] = with_stage_meta(
                "elimination",
                trace_id,
                {"count": len(eliminated), "items": eliminated},
                status=StageStatus.COMPLETED,
            )

            elapsed = (services.now() - start).total_seconds()
            results["status"] = FactoryRunStatus.SUCCESS.value
            results["completed_at"] = services.now().isoformat()
            results["elapsed_seconds"] = round(elapsed, 1)
            autonomy_summary = results.get("stages", {}).get("autonomy") or {}
            vector_summary = aggregate_vector_submission_metrics(submit_result)
            task_scan_summary = dict((autonomy_summary.get("task_scan") or {}).get("summary") or {})
            task_source_counts = dict(
                autonomy_summary.get("task_source_counts")
                or task_scan_summary.get("task_sources")
                or {}
            )
            bulk_stock_matrix_family_counts = dict(
                task_scan_summary.get("bulk_stock_matrix_family_counts") or {}
            )
            bulk_stock_matrix_allocation_pass_counts = dict(
                task_scan_summary.get("bulk_stock_matrix_allocation_pass_counts") or {}
            )
            factor_research_summary = dict((snapshot.get("factor_research") or {}).get("summary") or {})
            factor_refresh_summary = dict((snapshot.get("factor_research") or {}).get("freshness_repair") or {})
            readiness_summary = dict(results.get("stages", {}).get("readiness") or {})
            warmup_summary = dict(results.get("stages", {}).get("warmup") or {})
            backtest_audit_summary = aggregate_backtest_audit_metrics(backtest_report)
            submission_audit_summary = aggregate_submission_audit_metrics(submit_result)
            results["summary"] = build_success_run_summary(
                trace_id=trace_id,
                snapshot=snapshot,
                candidates=candidates,
                passed=passed,
                unique=unique,
                eliminated=eliminated,
                spawn_report=spawn_report,
                submit_result=submit_result,
                quality_gate_report=quality_gate_report,
                backtest_report=backtest_report,
                autonomy_summary=autonomy_summary,
                task_scan_summary=task_scan_summary,
                task_source_counts=task_source_counts,
                bulk_stock_matrix_family_counts=bulk_stock_matrix_family_counts,
                bulk_stock_matrix_allocation_pass_counts=bulk_stock_matrix_allocation_pass_counts,
                factor_research_summary=factor_research_summary,
                factor_refresh_summary=factor_refresh_summary,
                readiness_summary=readiness_summary,
                warmup_summary=warmup_summary,
                backtest_audit_summary=backtest_audit_summary,
                submission_audit_summary=submission_audit_summary,
                vector_summary=vector_summary,
                elapsed=elapsed,
            )
            results["summary"]["tradeability_certification"] = dict(
                results.get("tradeability_certification") or {}
            )
            results["research_window"] = build_research_window_status(results["summary"])
            results["summary"]["research_window"] = dict(results.get("research_window") or {})
            if full_market_topn:
                results["summary"]["full_market_topn"] = full_market_topn
            results["summary"]["spawn_policy_version"] = (
                dict(spawn_report.get("summary") or {}).get("policy_version")
            )
            results["summary"] = self._apply_research_plane_summary(
                results["summary"],
                research_plane,
            )
            results["summary"] = self._apply_governance_plane_summary(
                results["summary"],
                results["governance_plane"],
            )
            observe_first_summary = dict(quality_gate_report.get("observe_first") or {})
            if observe_first_summary:
                results["summary"].update(
                    {
                        "observe_first_enabled": bool(observe_first_summary.get("enabled")),
                        "observe_first_mode": observe_first_summary.get("mode"),
                        "observed_candidate_count": int(
                            observe_first_summary.get("deduped_observe_intake_count")
                            or observe_first_summary.get("observe_intake_count")
                            or 0
                        ),
                        "pre_observe_hard_reject_count": int(
                            observe_first_summary.get("pre_observe_hard_reject_count") or 0
                        ),
                        "gate3_pre_observe_block_count": int(
                            observe_first_summary.get("gate3_pre_observe_block_count") or 0
                        ),
                        "pre_observe_gate_removed": bool(
                            observe_first_summary.get("pre_observe_gate_removed")
                        ),
                        "legacy_gate_report_mode": observe_first_summary.get(
                            "legacy_gate_report_mode"
                        ),
                        "legacy_gate_executed": bool(
                            observe_first_summary.get("legacy_gate_executed")
                        ),
                        "legacy_funnel_executed": bool(
                            observe_first_summary.get("legacy_funnel_executed")
                        ),
                        "evidence_scoring_mode": (
                            observe_first_summary.get("evidence_scoring_mode")
                            or quality_gate_report.get("evidence_scoring_mode")
                        ),
                        "stock_first_flow": "observe_first",
                    }
                )
            results["summary"].update(build_layered_run_summary(results["summary"], submit_result))
            apply_run_audit(results, persistence_failures=persistence_failures)
            submit_log_summary = {
                "created": submit_result.get("created", 0),
                "created_total": submit_result.get("created_total", 0),
                "created_strategy_pool": submit_result.get("created_strategy_pool", 0),
                "created_audit_only": submit_result.get("created_audit_only", 0),
                "submitted": submit_result.get("submitted", 0),
                "gate_3_input": submit_result.get("gate_3_input", len(unique)),
                "gate_3_passed": submit_result.get("gate_3_passed", 0),
                "gate_3_failed": submit_result.get("gate_3_failed", 0),
                "gate_3_recorded": submit_result.get("gate_3_recorded", 0),
                "gate3_quality_recorded": submit_result.get("gate3_quality_recorded", 0),
                "gate3_record_quality_qualified_count": submit_result.get(
                    "gate3_record_quality_qualified_count",
                    0,
                ),
                "gate3_record_diagnostic_only_count": submit_result.get(
                    "gate3_record_diagnostic_only_count",
                    0,
                ),
                "gate_3_failure_topn": list(submit_result.get("gate_3_failure_reason_topn") or [])[:5],
                "validation_grade_counts": dict(results["summary"].get("validation_grade_counts") or {}),
                "qualified_validation_grade_counts": dict(
                    results["summary"].get("qualified_validation_grade_counts") or {}
                ),
                "diagnostic_validation_grade_counts": dict(
                    results["summary"].get("diagnostic_validation_grade_counts") or {}
                ),
            }

            logger.info(
                "StrategyFactory: completed in %.1fs — spawned %d, backtest passed %d, dedup %d, submitted %s, eliminated %d",
                elapsed,
                len(candidates),
                len(passed),
                len(unique),
                submit_log_summary,
                len(eliminated),
            )
        except Exception as exc:
            elapsed = (services.now() - start).total_seconds()
            logger.error("StrategyFactory: run_once failed: %s", exc, exc_info=True)
            results["status"] = FactoryRunStatus.FAILED.value
            results["completed_at"] = services.now().isoformat()
            results["elapsed_seconds"] = round(elapsed, 1)
            results["error"] = str(exc)
            results["summary"] = {"trace_id": trace_id, "elapsed_seconds": round(elapsed, 1), "error": str(exc)}
            results["summary"].update(build_layered_run_summary(results["summary"], None))
            apply_run_audit(results, persistence_failures=persistence_failures)

        return FactoryCycleOutcome(self._attach_result_contracts(results), persistence_failures)



__all__ = [
    "FactoryCycleDependencies",
    "FactoryCycleOutcome",
    "FactoryCyclePipeline",
    "FactoryCycleRunner",
    "FactoryRunContext",
    "FactoryRunResult",
    "FactoryStageResult",
]
