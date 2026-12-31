"""Fixed market clock, no provider and no runtime database."""

import sqlite3
from dataclasses import replace

import pytest

from strategy_factory.api import contracts
from strategy_factory.domain.stage_status import build_stage_result


def test_stage_payload_cannot_override_failure():
    result = build_stage_result(
        "actual",
        status="alien",
        payload={
            "stage": "fake",
            "ok": True,
            "status": "completed",
            "warning_count": 0,
            "warnings": ["previous"],
            "attempt_count": 0,
        },
    )
    assert (result["stage"], result["status"], result["ok"]) == (
        "actual",
        "failed",
        False,
    )
    assert result["warning_count"] == result["attempt_count"] == 0


def identity():
    return contracts.FactoryIdentity(
        run_id="run",
        dispatch_id="dispatch",
        task_id="task",
        candidate_id="candidate",
        strategy_version_id="version",
        trial_id="trial",
        trial_family="family",
        column_id="column",
        execution_version="rules",
        calendar_version="CN1",
    )


def evidence(**changes):
    fields = dict(
        source="quotes",
        evidence_type="nav",
        payload={"nav": 0},
        available_at="2026-12-31T16:01+08:00",
        observed_at="2026-12-31T08:02Z",
        source_at="2026-12-31T15:00+08:00",
        as_of="2027-01-04T00:01+08:00",
        exchange="XSHG",
        timezone_name="Asia/Shanghai",
        sessions={"2026-12-31", "2027-01-04"},
        calendar_version="CN1",
    )
    return contracts.FactoryEvidence.capture(identity(), **{**fields, **changes})


def test_time_and_content():
    first = evidence()
    assert first.to_dict()["trading_day"] == "2027-01-04"
    assert first.to_dict()["as_of"] == "2027-01-03T16:01:00+00:00"
    assert first.evidence_id == evidence(as_of="2027-01-03T16:01:00Z").evidence_id
    assert first.evidence_id != evidence(payload={"nav": 1}).evidence_id
    assert first.to_dict()["payload"]["nav"] == 0
    assert contracts.FactoryIdentity(**identity().to_dict()) == identity()
    with pytest.raises(ValueError):
        replace(identity(), trial_id=" ")


@pytest.mark.parametrize(
    "changes",
    [
        {"as_of": "2027-01-02T12:00+08:00"},
        {"as_of": "2027-01-01T12:00+08:00"},
        {"available_at": "2027-01-05T12:00Z"},
        {"observed_at": "2027-01-05T12:00Z"},
        {"source_at": "2026-12-31"},
        {"available_at": "2026-12-31T16:01"},
        {"calendar_version": "old"},
        {"sessions": set()},
        {"timezone_name": "invalid"},
        {"payload": {"nav": float("nan")}},
    ],
)
def test_invalid_time_or_snapshot(changes):
    with pytest.raises(ValueError):
        evidence(**changes)


def test_legacy_mapping():
    assert contracts.identity_view({"name": "task", "id": 42})["status"] == "unknown"
    assert contracts.identity_view(identity().to_dict())["status"] == "bound"
    assert (
        contracts.identity_view({"task_id": "a"}, {"task_id": "b"})["status"]
        == "blocked"
    )


@pytest.mark.parametrize("sqlite", [False, True])
@pytest.mark.asyncio
async def test_handoff_replay_conflict_and_missing_readback(sqlite, tmp_path):
    from strategy_factory.infrastructure.evidence_store import (
        deliver,
        MemoryEvidenceStore,
        SQLiteEvidenceStore,
    )

    path = tmp_path / "only-test.sqlite"
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    if sqlite:
        driver = SQLiteAdapter(path=path)
        await driver.initialize()
        store = SQLiteEvidenceStore(driver.factory)
    else:
        store = MemoryEvidenceStore()
    original = store.read

    async def missing(key):
        return None

    store.read = missing
    lost = await deliver(
        store, evidence(), sender="event", receiver="strategy", operation="accept"
    )
    assert not lost["reported"] and lost["retryable"]
    store.read = original
    if sqlite:
        await driver.close()
        driver = SQLiteAdapter(path=path)
        await driver.initialize()
        store = SQLiteEvidenceStore(driver.factory)
    args = dict(sender="event", receiver="strategy", operation="accept")
    confirmed = await deliver(store, evidence(), **args, attempt=2)
    assert confirmed["reported"] and confirmed["receipt_id"] == lost["receipt_id"]
    assert (await store.read(confirmed["handoff_id"]))[
        "evidence"
    ] == evidence().to_dict()
    assert (await deliver(store, evidence(), **args))["receipt_id"] == confirmed[
        "receipt_id"
    ]
    conflict = await deliver(store, evidence(payload={"nav": 4}), **args)
    assert not conflict["reported"] and not conflict["retryable"]
    if sqlite:
        with sqlite3.connect(path) as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM strategy_factory_run_artifacts"
                ).fetchone()[0]
                == 1
            )
            db.execute("UPDATE strategy_factory_run_artifacts SET payload_json='{}'")
        db.close()
        assert not (await deliver(store, evidence(), **args))["reported"]
        await driver.close()


def test_zero_and_absence_are_distinct():
    assert contracts.measurement(0, source="provider")["status"] == "measured"
    assert (
        contracts.measurement(None, source="provider", missing_reason="not_due")[
            "value"
        ]
        is None
    )
    with pytest.raises(ValueError):
        contracts.measurement(None, source="provider")


def test_runtime_identity_projection():
    from strategy_factory.contracts.factory_runs import FactoryRunContract
    from strategy_factory.contracts.candidate_contract import (
        apply_resolved_candidate_envelope,
    )
    from strategy_factory.application.scheduling.feedback import (
        update_scheduler_family_gate_feedback,
    )

    run = FactoryRunContract.from_mapping(
        dict(
            run_id="run",
            factory="market_event_ingest",
            status="running",
            params={"dispatch_id": "dispatch"},
        )
    )
    assert run.to_dict()["identity"]["fields"] == {
        "run_id": "run",
        "dispatch_id": "dispatch",
    }
    item = apply_resolved_candidate_envelope(
        {
            "candidate_id": "C",
            "research_task": {"task_id": "T"},
            "strategy_type": "ma_cross",
            "params": {"period": 9},
        }
    )
    assert item["identity"]["fields"]["task_id"] == "T"
    assert item["identity"]["fields"]["candidate_id"] == "C"
    _, summary = update_scheduler_family_gate_feedback(
        {}, {"run_id": "run", "submit_result": {"strategies": [item]}}, cycle_count=1
    )
    assert summary["source_identities"][0]["fields"]["candidate_id"] == "C"


def test_task_serialization_preserves_explicit_identity():
    from strategy_factory.domain.research_tasks import ResearchTaskSpec

    spec = ResearchTaskSpec.from_dict(identity().to_dict())
    assert spec.to_dict()["identity"]["fields"] == identity().to_dict()
    assert (
        ResearchTaskSpec.from_dict(spec.to_dict()).to_dict()["identity"]
        == spec.to_dict()["identity"]
    )


@pytest.mark.asyncio
async def test_repository_handoff(tmp_path):
    from strategy_factory.infrastructure.storage.strategy_ai_repos.factory_runs import (
        _FactoryRunsMixin,
    )
    from strategy_factory.infrastructure.evidence_store import MemoryEvidenceStore

    store = MemoryEvidenceStore()
    args = dict(sender="factor", receiver="strategy", operation="admit", store=store)
    repo = _FactoryRunsMixin()
    first = await repo.deliver_factory_evidence(evidence(), **args)
    second = await repo.deliver_factory_evidence(evidence(), **args, attempt=2)
    assert first["receipt_id"] == second["receipt_id"]
    assert len(store.records) == 1


@pytest.mark.asyncio
async def test_driver_handoff_restart(tmp_path):
    import asyncio
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    path = tmp_path / "driver.sqlite"
    args = dict(sender="factor", receiver="strategy", operation="accept")
    for _ in range(2):
        db = SQLiteAdapter(path=path)
        try:
            await db.initialize()
            receipts = await asyncio.gather(
                *(
                    db.factory.deliver_factory_evidence(evidence(), **args)
                    for _ in range(3)
                )
            )
            assert all(row["reported"] for row in receipts)
            rows = await db.list_strategy_factory_run_artifacts("run")
            assert len(rows) == 1
            assert rows[0]["payload_json"]["evidence"] == evidence().to_dict()
        finally:
            await db.close()


def test_nested_conflict_survives_roundtrip():
    view = contracts.identity_view({"task_id": "a"}, {"task_id": "b"})
    assert contracts.identity_view({"identity": view})["status"] == "blocked"
    assert (
        contracts.identity_view(
            {"identity": {"fields": {"run_id": "a"}}, "run_id": "b"}
        )["status"]
        == "blocked"
    )
    with pytest.raises(ValueError):
        evidence(timezone_name="UTC", sessions={"2027-01-03"})


@pytest.mark.asyncio
async def test_transaction_failure_then_retry(tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    db = SQLiteAdapter(path=tmp_path / "atomic.sqlite")
    args = dict(sender="event", receiver="strategy", operation="review")
    try:
        async with db.acquire() as conn:
            async with conn.transaction():
                nested = await db.factory.deliver_factory_evidence(evidence(), **args)
                assert not nested["reported"]
            await conn.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON strategy_factory_run_artifacts
                                  BEGIN SELECT RAISE(ABORT, 'forced rollback'); END""")
            failed = await db.factory.deliver_factory_evidence(evidence(), **args)
            assert failed["retryable"] and not failed["reported"]
            assert not await conn.fetchrow(
                "SELECT state_key FROM strategy_factory_scheduler_state WHERE state_key=$1",
                failed["handoff_id"],
            )
            await conn.execute("DROP TRIGGER reject_receipt")
            retry = await db.factory.deliver_factory_evidence(
                evidence(), attempt=2, **args
            )
            assert retry["reported"] and retry["receipt_id"] == failed["receipt_id"]
            await conn.execute(
                "UPDATE strategy_factory_run_artifacts SET artifact_version='0'"
            )
            assert not (await db.factory.deliver_factory_evidence(evidence(), **args))[
                "reported"
            ]
    finally:
        await db.close()


def test_handoff_across_interpreter_restarts(tmp_path):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / "restart.sqlite"
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(filter(None, sys.path)),
        AIASK_SQLITE_PATH=str(path),
        AKSHARE_MCP_SQLITE_PATH=str(path),
        AIASK_RUNTIME_HOME=str(tmp_path),
    )
    script = """
import asyncio,json,runpy,sys
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.infrastructure.mcp_adapters import StrategyFactoryRepositoryAdapter
from strategy_factory.infrastructure.factory_repository import register_factory_repository
from strategy_factory.infrastructure.factory_schema import register_factory_schema
register_factory_schema()
register_factory_repository()
fixture = runpy.run_path(sys.argv[1])
async def main():
    db = SQLiteAdapter(path=sys.argv[2])
    try:
        await db.initialize()
        adapter = StrategyFactoryRepositoryAdapter(db)
        receipt = await adapter.deliver_factory_evidence(
            fixture["evidence"](), sender="factor", receiver="strategy",
            operation="accept", attempt=int(sys.argv[3]))
        rows = await db.list_strategy_factory_run_artifacts("run")
        assert receipt["reported"] and len(rows)==1
        print(json.dumps(receipt))
    finally:
        await db.close()
asyncio.run(main())
"""
    receipts = []
    for attempt in ("1", "2"):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                script,
                str(Path(__file__).resolve()),
                str(path),
                attempt,
            ],
            env=env,
            cwd=tmp_path,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        receipts.append(json.loads(result.stdout.splitlines()[-1]))
    assert path.exists()
    assert receipts[0]["receipt_id"] == receipts[1]["receipt_id"]
    assert [r["attempt"] for r in receipts] == [1, 2]
