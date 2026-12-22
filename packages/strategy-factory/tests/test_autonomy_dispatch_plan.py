from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from strategy_factory.application import autonomy_lifecycle
from strategy_factory.application.scheduling.executor import TaskExecutor
from strategy_factory.application.scheduling.planner import DispatchPlanner
from strategy_factory.application.scheduling.policy import ResearchLimits, SchedulingPolicy
from strategy_factory.application.services.task_orchestrator import AutonomyReplay, TaskOrchestrator


def task(index: int, source="snapshot"):
    return {
        "task_source": source,
        "priority": 10 - index,
        "task_key": f"{source}-{index}",
        "task_id": f"{source}-{index}",
        "generation_limit": 2,
        "candidate_family": "momentum",
        "target_symbols": [f"{600000 + index}"],
    }


class Scanner:
    async def scan(self, db, snapshot):
        return {"tasks": [task(i) for i in range(5)], "summary": {"task_sources": {"snapshot": 5}}}

    @staticmethod
    def _build_task_source_counts(tasks):
        return dict(Counter(item["task_source"] for item in tasks))

    @staticmethod
    def _deduplicate_tasks(tasks):
        return list({item["task_key"]: item for item in tasks}.values())

    @staticmethod
    def _task_sort_key(item):
        return item["priority"]


def services(gateway, *, read_only=False, replay=None, matrix=True, **options):
    limits = ResearchLimits(scan_tasks=2, bulk_tasks=1, **options)
    bulk = SimpleNamespace(
        plan=AsyncMock(
            return_value={
                "tasks": [task(i, "bulk_stock_matrix") for i in range(5)],
                "summary": {"enabled": True, "next_task_offset": 13, "next_universe_offset": 42},
                "full_market_score_rows": [{"code": "600000", "score": 88}],
                "full_market_topn": {"available": True, "constituents": [{"code": "600000"}]},
            }
        )
    )
    planner = DispatchPlanner(
        scanner_factory=Scanner,
        matrix=bulk,
        limits=limits,
        policy=SchedulingPolicy(calendar=object(), matrix_enabled=matrix, matrix_window="off_hours"),
        now=lambda: datetime(2026, 12, 21, 16, tzinfo=timezone.utc),
        cycle_index=7,
        cursor={"next_task_offset": 9, "next_universe_offset": 12},
        execution_mode="legacy_primary",
    )
    executor = TaskExecutor(
        autonomy_gateway=gateway,
        gateway_db=object(),
        lifecycle=autonomy_lifecycle,
        limits=limits,
        check_cancelled=lambda: None,
    )
    return TaskOrchestrator(planner=planner, executor=executor, replay=replay, read_only=read_only)


class Gateway:
    def __init__(self):
        self.batches = []
        self.active = self.max_active = 0

    async def generate_factory_candidates(self, db, snapshot, *, limit, source, research_task):
        self.batches.append((db, limit, source, research_task))
        self.active += 1
        self.max_active = max(self.active, self.max_active)
        try:
            await asyncio.sleep(0)
            return {
                "generation": {
                    "candidates": [{"candidate_id": research_task["task_id"], "strategy_type": "momentum"}]
                },
                "llm_generation": {"external_provider": {"status": "skipped"}},
                "lifecycle": {"state": "completed"},
            }
        finally:
            self.active -= 1


@pytest.mark.asyncio
async def test_explicit_scan_budget_rotation_and_matrix_window_do_not_mutate_an_input_cursor():
    pipeline = services(Gateway())
    plan = await pipeline.planner.plan(object(), {"factory_run_id": "one"}, {})
    assert plan.task_source_counts == {"snapshot": 2, "bulk_stock_matrix": 1}
    assert plan.task_budget_meta["clipped_bulk_task_count"] == 4
    assert plan.task_budget_meta["scan_research_task_budget"] == 2
    assert plan.task_budget_meta["selected_bulk_task_count"] == 1
    assert plan.full_market_topn["run_id"] == "one"
    assert plan.full_market_score_rows[0]["code"] == "600000"
    passed = pipeline.planner.matrix.plan.await_args.args[1]
    assert passed["bulk_stock_matrix_task_offset"] == 9 and passed["bulk_stock_matrix_universe_offset"] == 12
    assert passed["bulk_stock_matrix_cycle_index"] == 7
    assert pipeline.planner.cursor == {"next_task_offset": 9, "next_universe_offset": 12}

    scan_only = services(Gateway(), matrix=False)
    scan_plan = await scan_only.planner.plan(object(), {}, {})
    assert scan_plan.task_source_counts == {"snapshot": 2}
    assert scan_plan.task_budget_meta["selected_scan_task_count"] == 2
    scan_only.planner.matrix.plan.assert_not_called()


@pytest.mark.asyncio
async def test_planner_error_keeps_scan_lane_and_records_failure_reason():
    pipeline = services(Gateway())
    pipeline.planner.matrix.plan.side_effect = TimeoutError("matrix planning")
    plan = await pipeline.planner.plan(object(), {}, {})
    assert plan.bulk_report["summary"]["enabled"] is False
    assert plan.bulk_report["summary"]["skip_reason"] == "planner_error"
    assert len(plan.tasks) == 2 and plan.task_source_counts == {"snapshot": 2}


@pytest.mark.asyncio
async def test_executor_uses_per_host_repository_and_shadow_replays_without_generating_or_persisting():
    gateway = Gateway()
    replay = AutonomyReplay()
    primary = services(gateway, replay=replay, concurrency=1, bulk_concurrency=1)
    db = SimpleNamespace(
        save_strategy_task_run=AsyncMock(side_effect=[{"id": i} for i in (1, 2, 3)]),
        update_strategy_task_run=AsyncMock(),
    )
    first = await primary.run(db, {"factory_run_id": "primary"})
    assert len(first.generated_candidates) == 3
    assert gateway.max_active == 1 and len(gateway.batches) == 3
    assert all(db is primary.executor.gateway_db for db, *_ in gateway.batches)
    assert db.save_strategy_task_run.await_count == db.update_strategy_task_run.await_count == 3
    original = [dict(item) for item in first.generated_candidates]
    first.generated_candidates[0]["candidate_id"] = "modified_by_primary"
    shadow = services(gateway, read_only=True, replay=replay)
    second = await shadow.run(db, {"factory_run_id": "different"})
    assert second.generated_candidates == original
    assert db.save_strategy_task_run.await_count == db.update_strategy_task_run.await_count == 3
    assert len(gateway.batches) == 3
    shadow.planner.matrix.plan.assert_not_called()
    orphan = await services(gateway, read_only=True).run(db, {})
    assert orphan.stage_payload["skip_reason"] == "read_only_no_primary_batch"
    assert len(gateway.batches) == 3


@pytest.mark.asyncio
async def test_provider_capacity_and_per_task_health_are_applied_to_real_batch_execution():
    gateway = Gateway()
    health = {"health_status": "ok"}
    provider = SimpleNamespace(
        is_enabled=lambda: True,
        config=SimpleNamespace(max_concurrency=1),
        get_health_snapshot=lambda: health,
    )
    gateway.generation_service = SimpleNamespace(
        llm_generator=SimpleNamespace(external_provider=provider),
        _bulk_llm_enabled=lambda: True,
    )
    primary = services(gateway, concurrency=6, bulk_concurrency=10)
    result = await primary.run(object(), {})
    assert len(result.generated_candidates) == 3 and gateway.max_active == 1
    gateway.batches.clear()
    health.update({"scheduler_should_disable": True, "scheduler_skip_reason": "provider_paused"})
    await primary.run(object(), {})
    assert gateway.batches
    assert all(item[-1]["disable_external_llm"] for item in gateway.batches)
    assert all(item[-1]["external_llm_skip_reason"] == "provider_paused" for item in gateway.batches)


@pytest.mark.asyncio
async def test_cancelled_batch_joins_all_workers_before_return():
    started = asyncio.Event()
    finished = []

    async def generate(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            finished.append(kwargs["research_task"]["task_key"])

    pipeline = services(SimpleNamespace(generate_factory_candidates=generate), concurrency=3, bulk_concurrency=3)
    task_run = asyncio.create_task(pipeline.run(object(), {}))
    await asyncio.wait_for(started.wait(), timeout=1)
    task_run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_run
    assert len(finished) == 3
