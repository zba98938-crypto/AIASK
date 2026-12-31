"""Real queue, persistence and isolated readback with deterministic cycle inputs."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.application.factory_execution import build_run_artifacts
from strategy_factory.application.scheduling.persistence import persist_run_result
from strategy_factory.application.submission.persistence import StrategyUpsertService
from strategy_factory.infrastructure.factory_repository import FactoryRepository
from strategy_factory.cli.compare_replay import compare
from strategy_factory.cli.export_replay import export
from strategy_factory.cli.rehearse_factory import prepare
from strategy_factory.cli.run_strategy_factory import StrategyFactoryRunner
from strategy_factory.contracts.research_plane_contract import build_candidate_artifact


class IsolatedCycle:
    def __init__(self, db, run_id):
        self.db, self.run_id = db, run_id

    async def run_once(self, *, dispatch_id, execution_mode, target_codes):
        stamp = datetime.now(timezone.utc).isoformat()
        candidate = dict(candidate_id="synthetic", params={"lookback": 7})
        summary = dict(
            dispatch_id=dispatch_id,
            requested_target_codes=target_codes,
            covered_target_codes=target_codes,
            missing_target_codes=[],
            coverage_complete=True,
            candidates_spawned=1,
            formal_submission_count=0,
            formal_acceptance_count=None,
        )
        row = dict(
            run_id=self.run_id,
            status="success_observe_only",
            summary=summary,
            execution_mode=execution_mode,
            engine_version="engine-offline",
            started_at=stamp,
            completed_at=stamp,
            research_plane=dict(
                candidate_artifact=build_candidate_artifact([candidate])
            ),
        )
        row["artifacts"] = build_run_artifacts(row)
        failures = []
        await persist_run_result(self.db, row, persistence_failures=failures)
        assert failures == []
        service = StrategyUpsertService()
        assert await service.persist_candidate(
            strategy_id="synthetic",
            candidate=dict(candidate, factory_run_id=self.run_id),
            data={"id": "synthetic"},
            metrics={},
            validation_report=None,
            risk_report=None,
            gate={},
            repository=FactoryRepository(self.db),
            refresh_existing=False,
            read_only=False,
        )
        assert not service.drain_failures()
        return row


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 40])
async def test_replay_from_standalone_dispatch_and_native_storage(tmp_path, size):
    source = tmp_path / "input.db"
    db = SQLiteAdapter(path=source)
    await db.initialize()
    await db.close()
    plan = prepare(source, tmp_path / "old", tmp_path / "new", provider=SQLiteAdapter)
    day = "2026-01-05"
    targets = [f"{i + 1:06d}" for i in range(size)]
    work = dict(
        days=[day],
        historical_replay=True,
        shards=[dict(day=day, key="logical", old="d0", new="d1", target_codes=targets)],
        run_pairs=[dict(day=day, key="r", old="r0", new="r1")],
    )
    exports = []
    for i, side in enumerate(("old", "new")):
        db = SQLiteAdapter(path=Path(plan["copies"][side]["path"]))
        await db.initialize()
        try:
            await db.create_strategy_factory_dispatch(
                dict(
                    dispatch_id=f"d{i}",
                    status="queued",
                    execution_mode="stock_first_observe_primary",
                    metadata=dict(runner="external", target_codes=targets),
                )
            )
            runner = StrategyFactoryRunner()
            claim = await runner._claim_queued_dispatch({"db_provider": lambda: db})
            await runner._run_claimed(IsolatedCycle(db, f"r{i}"), claim)
        finally:
            await db.close()
        exported = export(plan, work, side, "synthetic-" + side)
        assert len(exported["records"]["states"]) == 1
        receipt = exported["records"]["receipts"][0]["value"]
        assert receipt["technical_success"] and not receipt["product_success"]
        assert receipt["formal_acceptance_count"] is None
        assert (
            receipt["requested_target_codes"]
            == receipt["covered_target_codes"]
            == targets
        )
        assert not receipt["missing_target_codes"]
        exports.append(exported)
    result = compare(plan, work, *exports)
    # Actual SQLite timestamps may cross a second between the two writes.
    assert result["missing"] == [] and result["business_accepted"] == 0
    assert all(
        change["kind"] in ("candidates", "states") for change in result["changes"]
    )
    assert all(row["candidate_objects"] == 1 for row in result["counts"].values())
    assert compare(
        plan,
        work,
        *exports,
        {r["ref"]: "independent insertion times" for r in result["changes"]},
    )["reconciled"]


@pytest.mark.asyncio
async def test_dispatch_receipt_survives_summary_budget_and_reopen(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("STRATEGY_FACTORY_RUN_SUMMARY_MAX_BYTES", "4096")
    path = tmp_path / "summary.db"
    db = SQLiteAdapter(path=path)
    await db.initialize()
    targets = [f"{i + 1:06d}" for i in range(40)]
    receipt = dict(
        dispatch_id="dispatch0",
        requested_target_codes=targets,
        covered_target_codes=targets[:24],
        missing_target_codes=targets[24:],
        target_code_reasons={code: ["not_measured"] for code in targets[24:]},
        coverage_complete=False,
        formal_submission_count=0,
        formal_acceptance_count=None,
        cycle_stage_reasons={},
        skip_reasons=[],
        product_success=False,
        product_reason="target_coverage_incomplete",
    )
    try:
        await db.save_strategy_factory_run(
            dict(
                run_id="primary",
                status="success",
                summary=dict(receipt, diagnostics="x" * 100000),
            )
        )
        with pytest.raises(ValueError, match="receipt_over_budget"):
            await db.save_strategy_factory_run(
                dict(
                    run_id="primary",
                    status="success",
                    summary=dict(
                        receipt, target_code_reasons={targets[-1]: ["x" * 100000]}
                    ),
                )
            )
    finally:
        await db.close()
    reopened = SQLiteAdapter(path=path)
    await reopened.initialize()
    try:
        row = await reopened.get_strategy_factory_run("primary")
        assert {key: row["summary"][key] for key in receipt} == receipt
        assert row["summary"]["truncated"] is True
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_dispatch_metadata_keeps_queue_and_terminal_evidence(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("STRATEGY_FACTORY_JSON_FIELD_MAX_BYTES", "4096")
    path = tmp_path / "dispatch.db"
    db = SQLiteAdapter(path=path)
    await db.initialize()
    targets = [f"{i:06d}" for i in range(40)]
    queue = dict(runner="external", target_codes=targets)
    receipt = dict(
        **queue,
        requested_target_codes=targets,
        covered_target_codes=targets,
        missing_target_codes=[],
        target_code_reasons={},
        coverage_complete=True,
        result_status="success_observe_only",
        product_success=False,
        formal_submission_count=0,
        formal_acceptance_count=None,
        artifact_refs=[dict(artifact_type="candidate_artifact", payload_hash="a" * 64)],
    )
    try:
        row = await db.create_strategy_factory_dispatch(
            dict(
                dispatch_id="dispatch",
                metadata=dict(queue, diagnostics="x" * 100000),
            )
        )
        assert {k: row["metadata"][k] for k in queue} == queue
        await db.update_strategy_factory_dispatch(
            "dispatch",
            expected_status="queued",
            status="running",
            run_id="run",
        )
        with pytest.raises(ValueError, match="receipt_over_budget"):
            await db.update_strategy_factory_dispatch(
                "dispatch",
                expected_status="running",
                status="success",
                metadata=dict(receipt, artifact_refs=[{"payload_hash": "x" * 100000}]),
            )
        assert (await db.get_strategy_factory_dispatch("dispatch"))[
            "status"
        ] == "running"
        await db.update_strategy_factory_dispatch(
            "dispatch",
            expected_status="running",
            status="success",
            metadata=dict(receipt, diagnostics="x" * 100000),
        )
    finally:
        await db.close()
    reopened = SQLiteAdapter(path=path)
    await reopened.initialize()
    try:
        row = await reopened.get_strategy_factory_dispatch("dispatch")
        assert row["status"] == "success"
        assert {k: row["metadata"][k] for k in receipt} == receipt
        assert row["metadata"]["truncated"] is True
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_sql_compaction_preserves_complete_run_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATEGY_FACTORY_JSON_FIELD_MAX_BYTES", "4096")
    db = SQLiteAdapter(path=tmp_path / "heavy.db")
    await db.initialize()
    receipt = dict(
        dispatch_id="dispatch",
        missing_target_codes=[],
        formal_acceptance_count=None,
        requested_target_codes=[f"{i:06d}" for i in range(40)],
        cycle_stage_reasons={"failed": ["market_unavailable"]},
    )
    try:
        await db.save_strategy_factory_run(
            dict(
                run_id="run",
                status="partial",
                summary=dict(receipt, quality_gate={"sample": 1}),
            )
        )
        row = await db.get_strategy_factory_run("run")
        assert {k: row["summary"][k] for k in receipt} == receipt
    finally:
        await db.close()
