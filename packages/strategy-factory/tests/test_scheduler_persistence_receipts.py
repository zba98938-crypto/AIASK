"""Keep negative receipts in the existing persistence audit and retain successful writes."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from strategy_factory.application.scheduling.persistence import persist_run_result


def result():
    return {
        "run_id": "run-4",
        "status": "success",
        "summary": {"submitted": 1},
        "full_market_topn": {
            "snapshot_id": "snapshot-4",
            "as_of_date": "2026-06-08",
            "topn_n": 1,
            "constituents": [{"code": "600000", "score": 0}],
        },
        "_full_market_score_rows": [
            {"code": "600000", "composite_score": 0},
            {"code": "000001", "composite_score": 0},
        ],
        "artifacts": [{"artifact_type": "first"}, {"artifact_type": "second"}],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", [{}, {"status": "refused"}, {"other": 1}, {"status": "unknown"}, 0])
async def test_unrecognized_run_receipt_is_never_an_acknowledgement(receipt):
    failures = []
    run = result()
    db = SimpleNamespace(save_strategy_factory_run=AsyncMock(return_value=receipt))
    await persist_run_result(db, run, persistence_failures=failures)
    assert [item["operation"] for item in failures] == ["save_strategy_factory_run"]
    assert run["summary"]["persistence_failures"] == failures
    assert run["status"].startswith("partial")


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", [False, None, {}, {"ok": False}, {"status": "refused"}, {"error": "not saved"}])
async def test_each_refused_optional_save_is_audited_independently(monkeypatch, receipt):
    monkeypatch.setenv("STRATEGY_FACTORY_GATE3_RECORD_ONLY_ENABLED", "0")
    run, failures = result(), []
    db = SimpleNamespace(
        save_strategy=AsyncMock(return_value=receipt),
        save_strategy_factory_topn_snapshot=AsyncMock(return_value=receipt),
        replace_strategy_factory_full_market_scores=AsyncMock(return_value=receipt),
        save_strategy_factory_run_artifact=AsyncMock(side_effect=[receipt, True]),
        save_strategy_factory_run=AsyncMock(return_value=None),
    )
    await persist_run_result(db, run, persistence_failures=failures)
    assert [entry["operation"] for entry in failures] == [
        "save_strategy_factory_run_artifact:first",
        "save_strategy:topn_portfolio_candidate",
        "save_strategy_factory_topn_snapshot",
        "replace_strategy_factory_full_market_scores",
    ]
    assert run["summary"]["persistence_failures"] == failures
    assert [ref["artifact_type"] for ref in run["artifact_refs"]] == ["second"]
    assert run["status"].startswith("partial")
    db.save_strategy_factory_run.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1, 3, -1, {"success": True, "count": 1}])
async def test_incomplete_score_counts_and_mismatched_rows_cannot_publish_false_references(monkeypatch, count):
    monkeypatch.setenv("STRATEGY_FACTORY_GATE3_RECORD_ONLY_ENABLED", "0")
    run, failures = result(), []
    db = SimpleNamespace(
        save_strategy=AsyncMock(return_value={"id": "other", "status": "draft"}),
        save_strategy_factory_topn_snapshot=AsyncMock(return_value={"snapshot_id": "other", "run_id": "run-4"}),
        replace_strategy_factory_full_market_scores=AsyncMock(return_value=count),
        save_strategy_factory_run_artifact=AsyncMock(return_value={"run_id": "other", "artifact_type": "first"}),
        save_strategy_factory_run=AsyncMock(return_value=True),
    )
    await persist_run_result(db, run, persistence_failures=failures)
    assert len(failures) == 5 and not run["artifact_refs"]
    assert db.replace_strategy_factory_full_market_scores.await_args.kwargs["snapshot_id"] == "snapshot-4"
    assert run["full_market_topn"]["snapshot_id"] == "snapshot-4"


@pytest.mark.asyncio
async def test_native_sqlite_receipts_keep_artifacts_snapshot_and_zero_scores(tmp_path, monkeypatch):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema

    monkeypatch.setenv("STRATEGY_FACTORY_GATE3_RECORD_ONLY_ENABLED", "0")
    register_factory_schema()
    db = SQLiteAdapter(tmp_path / "receipts.sqlite3")
    await db.initialize()
    try:
        run, failures = result(), []
        await persist_run_result(db, run, persistence_failures=failures)
        assert not failures
        assert len(run["artifact_refs"]) == 2
        assert await db.count_strategy_factory_full_market_scores("run-4") == 2
        assert (await db.get_strategy_factory_topn_snapshot("run-4"))["constituents"][0]["score"] == 0
        assert (await db.get_strategy_factory_run("run-4"))["status"] == run["status"]
        assert (await db.get_strategy("factory_topn_run-4"))["status"] == "draft"
    finally:
        await db.close()
