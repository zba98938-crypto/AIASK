"""Round-trip shard status, run identity, coverage and product evidence on SQLite."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.application.factory_execution import FactoryExecutionMode
from strategy_factory.application.scheduling.dispatch import DispatchQueue
from strategy_factory.application.scheduling.policy import DispatchLimits
from strategy_factory.cli.run_strategy_factory import StrategyFactoryRunner, _normalize_cycle_result


CODES = [f"{index:06d}" for index in range(1, 201)]


def _confirmed(codes):
    return {
        "candidates_spawned": 2, "recorded_candidate_count": 2, "candidate_recording_complete": True,
        "submitted": 0, "formal_incubation_count": 1, "formal_submission_count": 1,
        "requested_target_codes": codes, "covered_target_codes": codes, "missing_target_codes": [],
        "coverage_complete": True, "cycle_stage_statuses": {"backtest": "completed", "submit": "completed"},
    }


async def _batch(path, status, *, summary=None, run_id=lambda i: f"run-{i}", mode=None):
    db = SQLiteAdapter(path=path)
    queue = DispatchQueue(DispatchLimits(), lambda: datetime.now(timezone.utc))
    mode = mode or FactoryExecutionMode.STOCK_FIRST_OBSERVE_PRIMARY
    count = 0

    async def cycle(store, *, execution_mode, dispatch_id, target_codes):
        nonlocal count
        count += 1
        raw = status(count) if callable(status) else status
        fields = summary(target_codes) if callable(summary) else dict(summary or {})
        return {
            "run_id": run_id(count), "status": raw, "summary": {"dispatch_id": dispatch_id, **fields},
            "execution_mode": execution_mode.value, "artifact_refs": [{"artifact_type": "research_plane"}],
        }

    async def enqueue(_, *, execution_mode, target_codes):
        payload = await queue.enqueue(db, mode=mode, engine="test", target_codes=target_codes, run=cycle)
        await queue.tasks[payload["dispatch_id"]]
        return payload

    try:
        await db.initialize()
        runner = StrategyFactoryRunner(dispatch_run=True, target_codes=CODES)
        runner._scheduler = SimpleNamespace(dispatch_run=enqueue, get_dispatch_status=lambda key: queue.get(db, key))
        runner._runtime_kwargs = {}
        result = await runner.run_once()
        rows = [await db.get_strategy_factory_dispatch(row["dispatch_id"]) for row in result["data"]["dispatches"]]
        return result, rows
    finally:
        await queue.close_admission()
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["success_observe_only", "success_no_submission", "success_no_strategy"])
async def test_technical_completion_never_upgrades_non_product_shards(tmp_path, raw):
    result, rows = await _batch(tmp_path / "observe.sqlite3", raw)
    assert result["product_success"] is result["success"] is False
    assert result["technical_success"] is True and result["status"] == raw
    assert result["data"]["run_ids"] == [f"run-{i}" for i in range(1, 6)]
    summary = result["data"]["summary"]
    assert summary["dispatch_count"] == 5 and summary["not_dispatched_count"] == 0
    assert summary["requested_target_codes"] == summary["dispatched_target_codes"] == CODES
    assert summary["covered_target_codes"] == []
    assert summary["missing_target_codes"] == CODES
    assert summary["result_status_counts"] == {raw: 5}
    assert summary["formal_submission_count"] is None
    assert len(rows) == 5
    for i, row in enumerate(rows, 1):
        assert row["run_id"] == f"run-{i}" and row["status"] == "success"
        assert row["metadata"]["result_status"] == raw
        assert row["metadata"]["product_success"] is False
        assert row["metadata"]["product_reason"] == raw
        assert raw in row["message"] and row["run_id"] in row["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["skipped", "partial_llm", "partial_infra", "failed"])
async def test_stopped_shards_retain_reasons_and_all_unissued_targets(tmp_path, raw):
    reasons = [f"block-{i}" for i in range(24)]
    receipt = {
        "skip_reason": "readiness_blocked", "factory_readiness_blocking_reason_codes": reasons,
        "cycle_stage_statuses": {"readiness": "failed", "backtest": "not_run"},
        "cycle_stage_reasons": {"backtest": "readiness_blocked"},
        "factor_research_refresh_attempted": False, "factor_research_refresh_status": "disabled",
    }
    result, rows = await _batch(tmp_path / "stopped.sqlite3", raw, summary=receipt)
    assert len(rows) == 1
    assert result["product_success"] is result["technical_success"] is False
    assert result["status"] == raw
    assert result["run_ids"] == ["run-1"]
    summary = result["data"]["summary"]
    assert summary["planned_dispatch_count"] == 5
    assert summary["not_dispatched_count"] == 4
    assert summary["not_dispatched_target_codes"] == CODES[40:]
    assert summary["missing_target_codes"] == CODES
    assert summary["stopped_after_dispatch_id"] == rows[0]["dispatch_id"]
    assert summary["not_dispatched_reason"] == raw
    assert {key: rows[0]["metadata"].get(key) for key in receipt} == receipt
    assert result["data"]["dispatches"][0]["metadata"]["result_status"] == raw


@pytest.mark.asyncio
async def test_confirmed_formal_submissions_and_coverage_all_shards(tmp_path):
    result, rows = await _batch(tmp_path / "confirmed.sqlite3", "success", summary=_confirmed)
    assert result["product_success"] is True and result["technical_success"] is True
    assert result["run_ids"] == [row["run_id"] for row in rows]
    summary = result["data"]["summary"]
    assert summary["covered_target_codes"] == CODES and summary["coverage_complete"] is True
    assert summary["missing_target_codes"] == []
    assert summary["formal_submission_count"] == summary["formal_incubation_count"] == 5
    assert summary["submitted"] == 0
    assert summary["recorded_candidate_count"] == 10


@pytest.mark.asyncio
async def test_mixed_outcomes_do_not_upgrade_a_batch(tmp_path):
    result, rows = await _batch(tmp_path / "mixed.sqlite3", lambda i: "success" if i == 1 else "success_observe_only",
                                summary=_confirmed)
    assert result["product_success"] is False and result["technical_success"] is True
    assert result["status"] == "partial"
    assert result["data"]["summary"]["result_status_counts"] == {"success": 1, "success_observe_only": 4}
    assert rows[1]["metadata"]["product_success"] is False


@pytest.mark.parametrize("patch,reason", [
    ({"recorded_candidate_count": 0}, "candidate_evidence_missing"),
    ({"candidates_spawned": 0}, "candidate_evidence_missing"),
    ({"candidate_recording_complete": False}, "candidate_evidence_missing"),
    ({"formal_incubation_count": 0, "submitted": 8}, "no_formal_incubation"),
    ({"formal_submission_count": None}, "formal_submission_unconfirmed"),
    ({"formal_submission_count": True}, "formal_submission_unconfirmed"),
    ({"read_only": True}, "read_only"),
    ({"coverage_complete": False}, "target_coverage_incomplete"),
    ({"covered_target_codes": ["000001"]}, "target_coverage_incomplete"),
    ({"run_write_acknowledged": False}, "run_write_unconfirmed"),
])
def test_deny_missing_and_conflicting_direct_receipts(patch, reason):
    result = _normalize_cycle_result({
        "status": "success", "run_id": "r", "summary": {**_confirmed(CODES[:2]), **patch},
    })
    assert result["product_success"] is False and result["product_reason"] == reason
    assert result["technical_success"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier", [None, "same-run"])
async def test_missing_or_reused_run_identity_never_confirms_a_batch(tmp_path, identifier):
    result, _ = await _batch(tmp_path / "ids.sqlite3", "success", summary=_confirmed, run_id=lambda _: identifier)
    assert result["product_success"] is False
    assert result["data"]["summary"]["run_identity_complete"] is False
    assert result["run_ids"] == ([] if identifier is None else ["same-run"])


@pytest.mark.asyncio
async def test_wrong_poll_identity_preserves_pending_request_and_rejects_unrelated_result():
    async def enqueue(*args, **kwargs):
        return {"dispatch_id": "mine", "status": "queued"}

    async def poll(key):
        return {"dispatch_id": "other", "run_id": "unrelated", "status": "success"}

    runner = StrategyFactoryRunner(dispatch_run=True, target_codes=CODES)
    with pytest.raises(RuntimeError, match="identity"):
        await runner._execute_dispatch_run_batch(SimpleNamespace(dispatch_run=enqueue, get_dispatch_status=poll), {})
    assert runner._pending_batch_dispatch == "mine"


@pytest.mark.asyncio
async def test_empty_default_universe_does_not_dispatch_unscoped_work():
    async def enqueue(*args, **kwargs):
        raise AssertionError("empty universe must not become an unscoped run")

    async def empty(**kwargs):
        return []

    runner = StrategyFactoryRunner(dispatch_run=True, dispatch_default_universe=True)
    result = await runner._execute_dispatch_run_batch(
        SimpleNamespace(dispatch_run=enqueue), {"db_provider": lambda: SimpleNamespace(list_stock_universe=empty)},
    )
    assert result["status"] == "skipped"
    assert result["summary"]["skip_reason"] == "default_universe_empty"
    assert result["summary"]["dispatch_count"] == 0


@pytest.mark.asyncio
async def test_standalone_claim_executes_the_claimed_scope_and_finishes_exactly_that_dispatch(tmp_path):
    db = SQLiteAdapter(path=tmp_path / "claims.sqlite3")
    try:
        await db.initialize()
        await db.create_strategy_factory_dispatch({
            "dispatch_id": "external", "status": "queued", "execution_mode": "legacy_primary",
            "metadata": {"target_codes": ["000001"], "runner": "external"},
        })

        async def run_once(*, execution_mode, target_codes, dispatch_id=None):
            assert execution_mode == "legacy_primary"
            assert target_codes == ["000001"] and dispatch_id == "external"
            return {"run_id": "claimed", "status": "success_no_strategy", "summary": {"dispatch_id": dispatch_id}}

        runner = StrategyFactoryRunner(target_codes=["600001"])
        runner._scheduler = SimpleNamespace(run_once=run_once)
        runner._runtime_kwargs = {"db_provider": lambda: db}
        result = await runner.run_once()
        assert result["status"] == "success_no_strategy"
        row = await db.get_strategy_factory_dispatch("external")
        assert row["status"] == "success" and row["run_id"] == "claimed"
        assert row["metadata"]["result_status"] == "success_no_strategy"
        assert row["metadata"]["product_success"] is False
        assert runner._active_dispatch is None
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_two_queued_claims_cannot_execute_the_same_sqlite_request(tmp_path):
    db = SQLiteAdapter(path=tmp_path / "exclusive.sqlite3")
    try:
        await db.initialize()
        await db.create_strategy_factory_dispatch({"dispatch_id": "unique", "status": "queued"})
        claimed = await db.update_strategy_factory_dispatch("unique", status="running", expected_status="queued")
        assert claimed["status"] == "running"
        duplicate = await db.update_strategy_factory_dispatch("unique", status="running", expected_status="queued")
        assert duplicate is None
        await db.update_strategy_factory_dispatch("unique", status="success", run_id="real")
        duplicate = await db.update_strategy_factory_dispatch("unique", status="running", expected_status="queued")
        assert duplicate is None and (await db.get_strategy_factory_dispatch("unique"))["run_id"] == "real"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_deployed_cli_retains_its_sorted_universe_and_marks_preloaded_scope(monkeypatch, capsys):
    from strategy_factory.cli import run_strategy_factory as cli
    import json

    async def enqueue(_, *, execution_mode, target_codes):
        return {"status": "success", "dispatch_id": "one", "run_id": "r", "targets": target_codes}

    monkeypatch.setattr(cli, "_configure_runtime_env", lambda: None)
    monkeypatch.setattr(cli, "_load_default_universe", lambda limit: ["000003", "000004"])
    monkeypatch.setattr(cli, "_load_strategy_factory_runtime_kwargs", lambda: {})
    monkeypatch.setattr(cli, "_build_scheduler", lambda _: SimpleNamespace(dispatch_run=enqueue))
    args = cli.parse_args(["--once", "--json", "--dispatch-run", "--dispatch-default-universe"])
    assert await cli._run_async(args) == 0
    row = json.loads(capsys.readouterr().out)
    assert row["data"]["dispatches"][0]["targets"] == ["000003", "000004"]
    assert row["data"]["summary"]["default_universe_dispatch"] is True


@pytest.mark.asyncio
async def test_quiet_queue_does_not_claim_work_already_owned_by_scheduler(tmp_path):
    db = SQLiteAdapter(path=tmp_path / "internal.sqlite3")
    try:
        await db.initialize()
        await db.create_strategy_factory_dispatch({
            "dispatch_id": "busy", "status": "queued", "metadata": {"runner": "scheduler"},
        })
        assert await StrategyFactoryRunner()._claim_queued_dispatch({"db_provider": lambda: db}) is None
        assert (await db.get_strategy_factory_dispatch("busy"))["status"] == "queued"
    finally:
        await db.close()


def test_legacy_queue_acknowledgement_cannot_claim_a_product_without_terminal_results():
    from strategy_factory.application.scheduling.dispatch_results import summarize_dispatches

    payload = summarize_dispatches([["A"]], [{"status": "queued", "dispatch_id": "q"}], default_universe=False)
    normalized = _normalize_cycle_result(payload)
    assert normalized["technical_success"] is normalized["product_success"] is False
    assert payload["summary"]["coverage_complete"] is False
    assert payload["summary"]["shards"][0]["result_status"] is None


@pytest.mark.asyncio
async def test_uncertain_delivery_retains_prior_shards_and_the_undispatched_suffix():
    async def enqueue(_, *, execution_mode, target_codes):
        if target_codes[0] == "000041":
            raise OSError("queue write refused")
        return {
            "dispatch_id": "d1", "status": "success", "run_id": "r1",
            "metadata": {**_confirmed(target_codes), "product_success": True, "result_status": "success"},
        }

    runner = StrategyFactoryRunner(dispatch_run=True, target_codes=CODES)
    result = await runner._execute_dispatch_run_batch(SimpleNamespace(dispatch_run=enqueue), {})
    assert result["run_ids"] == ["r1"]
    assert result["status"] == "failed" and result["product_success"] is False
    assert result["summary"]["dispatch_count"] == 1
    assert result["summary"]["unconfirmed_target_codes"] == CODES[40:80]
    assert result["summary"]["not_dispatched_target_codes"] == CODES[80:]
    assert result["summary"]["missing_target_codes"] == CODES[40:]
    assert result["summary"]["not_dispatched_reason"] == "dispatch_unconfirmed"
    assert "queue write refused" in result["error"]


def _terminal(letter):
    return {"status": "success", "run_id": f"r-{letter}", "dispatch_id": f"d-{letter}",
            "metadata": {**_confirmed([letter]), "result_status": "success", "product_success": True}}


def test_no_receipt_or_extra_receipt_cannot_succeed_or_lose_the_denominator():
    from strategy_factory.application.scheduling.dispatch_results import summarize_dispatches

    empty = summarize_dispatches([["A"]], [], default_universe=False)
    assert not empty["technical_success"] and empty["summary"]["not_dispatched_target_codes"] == ["A"]
    extra = summarize_dispatches([["A"]], [_terminal("A"), _terminal("B")], default_universe=False)
    assert not extra["product_success"] and extra["summary"]["not_dispatched_count"] == 0
    assert extra["summary"]["formal_submission_count"] is None
    assert extra["product_reason"] == "unexpected_receipt"


def test_frozen_plan_replay_does_not_shift_lost_middle_shard_or_count_retries_twice():
    from strategy_factory.application.scheduling.dispatch_results import reconcile_receipts

    plan = {f"d-{code}": [code] for code in "ABC"}
    rows = [_terminal(code) for code in "CAA"]
    partial = reconcile_receipts(plan, rows)
    assert partial["missing_dispatch_ids"] == ["d-B"]
    assert partial["confirmed_formal_count"] == 2 and not partial["complete"]
    rows.append(_terminal("B"))
    restored = reconcile_receipts(plan, rows)
    assert restored["confirmed_formal_count"] == 3 and restored["complete"]
    for bad in [dict(_terminal("B"), run_id="r-C"), _terminal("D")]:
        assert not reconcile_receipts(plan, rows + [bad])["complete"]
    assert not reconcile_receipts(plan, rows[:3] + [dict(_terminal("B"), run_id="r-C")])["complete"]


@pytest.mark.asyncio
async def test_recreating_a_dispatch_never_requeues_or_changes_a_committed_run(tmp_path):
    db = SQLiteAdapter(path=tmp_path / "reconnect.sqlite")
    await db.initialize()
    try:
        request = {"dispatch_id":"d","status":"queued","metadata":{"target_codes":["B"]}}
        await db.create_strategy_factory_dispatch(request)
        await db.update_strategy_factory_dispatch("d",status="running",expected_status="queued")
        committed=await db.update_strategy_factory_dispatch("d",status="success",run_id="r",metadata={"formal_submission_count":1})
        assert await db.create_strategy_factory_dispatch(request)==committed
        assert await db.update_strategy_factory_dispatch("d",status="failed",run_id="late")==committed
        assert await db.update_strategy_factory_dispatch("d",status="running",expected_status="queued") is None
        assert await db.get_strategy_factory_dispatch("d")==committed
    finally:
        await db.close()
