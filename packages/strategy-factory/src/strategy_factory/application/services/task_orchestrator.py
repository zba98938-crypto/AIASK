"""Turn a dispatch plan and its execution into a typed research batch."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ...domain.research_tasks import ResearchBatchResult, ResearchTaskResult, ResearchTaskSpec, ResearchTaskStatus
from ..scheduling.executor import TaskExecutor
from ..scheduling.planner import DispatchPlanner
from ..scheduling.policy import provider_health


@dataclass(slots=True)
class AutonomyReplay:
    """One in-memory copy shared only by a primary run and its read-only comparison."""

    batch: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskOrchestrator:
    planner: DispatchPlanner
    executor: TaskExecutor
    read_only: bool = False
    replay: AutonomyReplay | None = None

    async def run(self, db: Any, snapshot: dict[str, Any]) -> ResearchBatchResult:
        if self.read_only:
            # The production autonomy gateway also writes experiments, task
            # state and domain events. Never invoke it for a shadow run.
            raw = deepcopy(self.replay.batch) if self.replay else None
            if raw is None:
                raw = {"stage": {"status": "skipped", "skip_reason": "read_only_no_primary_batch"}}
        else:
            self.executor.check_cancelled()
            health = provider_health(self.executor.autonomy_gateway)
            plan = await self.planner.plan(db, snapshot, health)
            raw = await self.executor.execute(db, snapshot, plan)
            if self.replay is not None:
                self.replay.batch = deepcopy(raw)
        return self._batch_result(raw)

    @staticmethod
    def _batch_result(raw: dict[str, Any]) -> ResearchBatchResult:
        stage = dict(raw.get("stage") or {})
        candidates = list(raw.get("candidates") or [])
        experiments = list(raw.get("experiments") or [])
        full_market_topn = dict(raw.get("full_market_topn") or {})
        full_market_score_rows = [
            dict(item or {}) for item in list(raw.get("full_market_score_rows") or []) if isinstance(item, dict)
        ]
        persistence_failures = list(stage.get("persistence_failures") or [])

        task_results_raw = list(stage.get("task_results") or [])
        task_results = []
        for item in task_results_raw:
            task_dict = dict(item.get("task") or {})
            spec = ResearchTaskSpec.from_dict(task_dict)
            status_raw = str(item.get("status") or "").strip().lower()
            try:
                status = ResearchTaskStatus(status_raw)
            except ValueError:
                status = ResearchTaskStatus.FAILED if status_raw == "failed" else ResearchTaskStatus.COMPLETED
            task_results.append(
                ResearchTaskResult(
                    task_spec=spec,
                    status=status,
                    generated_count=int(item.get("generated_count") or 0),
                    error=item.get("error"),
                    task_run_id=str(item["task_run_id"]) if item.get("task_run_id") is not None else None,
                    evidence_count=int(item.get("evidence_count") or 0),
                    external_llm_status=str(item.get("external_llm_status") or ""),
                    attempt_count=int(item.get("attempt_count") or 0),
                    selected_count=int(item.get("selected_count") or 0),
                    elapsed_seconds=float(item.get("elapsed_seconds") or 0.0),
                    last_error_type=item.get("last_error_type"),
                    last_error=item.get("last_error"),
                )
            )

        return ResearchBatchResult(
            task_results=task_results,
            generated_candidates=candidates,
            experiments=experiments,
            persistence_failures=persistence_failures,
            stage_payload=stage,
            full_market_topn=full_market_topn,
            full_market_score_rows=full_market_score_rows,
        )

    def build_task_briefs(self, batch: ResearchBatchResult) -> list[dict[str, Any]]:
        """Return condensed task briefs for use in run summary."""
        return [r.to_brief() for r in batch.task_results]

    @staticmethod
    def classify_tasks(
        tasks: list[dict[str, Any]],
    ) -> tuple[list[ResearchTaskSpec], dict[str, int]]:
        """Parse raw task dicts into typed specs and compute source counts.

        Returns:
            (specs, source_count_map)
        """
        specs: list[ResearchTaskSpec] = []
        source_counts: dict[str, int] = {}
        for raw in list(tasks or []):
            spec = ResearchTaskSpec.from_dict(raw)
            specs.append(spec)
            src = spec.task_source or "unknown"
            source_counts[src] = source_counts.get(src, 0) + 1
        return specs, source_counts


__all__ = ["AutonomyReplay", "TaskOrchestrator"]
