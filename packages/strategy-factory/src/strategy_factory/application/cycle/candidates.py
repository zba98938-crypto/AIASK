"""Generation and submission checkpoints for one cycle."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..compact_contracts import compact_backtest_report, compact_quality_gate_report
from ..research.runner import ResearchGenerationResult
from ..run_models import StageStatus
from ..services.candidate_pipeline import CandidatePipeline, CandidateServices
from ..services.cycle_artifacts import with_stage_meta
from .research import attach_research_artifact
from .state import CycleState


@dataclass(slots=True)
class GeneratedBatch:
    candidates: list[dict[str, Any]]
    spawn_report: dict[str, Any]
    full_market_topn: dict[str, Any]


@dataclass(slots=True)
class EvaluatedBatch:
    passed: list[dict[str, Any]]
    unique: list[dict[str, Any]]


async def generate_candidates(
    state: CycleState,
    readiness: dict[str, Any],
    generate: Callable[[Any, dict[str, Any]], Awaitable[ResearchGenerationResult]],
    record: Callable[..., Awaitable[None]],
    build_plane: Callable[..., dict[str, Any]],
) -> GeneratedBatch:
    results = state.results
    snapshot = state.snapshot
    trace_id = state.context.trace_id
    generation = await generate(state.context.db, snapshot)
    candidates = list(generation.generated_candidates)
    await record(
        results, state.persistence_failures, phase="generated",
        payload={
            "candidates": candidates,
            "snapshot_date": snapshot.get("date"),
            "execution_mode": state.context.execution_mode,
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

    research_plane = build_plane(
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
    return GeneratedBatch(candidates, spawn_report, full_market_topn)


async def screen_and_submit(
    state: CycleState,
    candidates: list[dict[str, Any]],
    services: CandidateServices,
    check_cancelled: Callable[[], None],
    record: Callable[..., Awaitable[None]],
) -> EvaluatedBatch:
    context = state.context
    results = state.results
    trace_id = context.trace_id
    check_cancelled()
    pipeline_run = await CandidatePipeline(context.factory_pkg, services).run(
        candidates,
        state.snapshot,
        context.db,
        read_only=bool(context.read_only),
        execution_mode=context.execution_mode,
    )
    await record(
        results, state.persistence_failures, phase="evaluated",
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
    return EvaluatedBatch(passed, unique)


async def check_eliminations(
    state: CycleState,
    check_cancelled: Callable[[], None],
) -> list[dict[str, Any]]:
    check_cancelled()
    eliminator = state.context.factory_pkg.EliminationChecker()
    eliminated = await eliminator.check(
        state.context.db, state.snapshot.get("fg_level", "neutral"), **state.read_options
    )
    state.results["stages"]["elimination"] = with_stage_meta(
        "elimination",
        state.context.trace_id,
        {"count": len(eliminated), "items": eliminated},
        status=StageStatus.COMPLETED,
    )
    return eliminated
