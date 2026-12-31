"""Offline P9 denominator and recovery checks."""

from contextlib import closing
import json
import sqlite3

import pytest

from strategy_factory.cli.service_baseline import measure, main
from strategy_factory.contracts.evidence import digest


@pytest.fixture
def snapshot(tmp_path):
    path = tmp_path / "snapshot.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
        CREATE TABLE factory_run_ledger(run_id PRIMARY KEY,factory_name,status,requested_at,started_at,finished_at,attempt_count,failure_kind,summary_json);
        CREATE TABLE strategy_factory_dispatches(dispatch_id PRIMARY KEY,run_id,status,requested_at,completed_at,metadata);
        CREATE TABLE kline_1d(code,time,open,high,low,close,volume,updated_at);
        CREATE TABLE strategy_holdout_seals(seal_id PRIMARY KEY,planned_end,frozen_at_utc);
        INSERT INTO factory_run_ledger VALUES('event','market_event_ingest','partial','2026-10-08T07:00Z','2026-10-08T07:01Z','2026-10-08T07:11Z',2,'provider_timeout','{}');
        INSERT INTO factory_run_ledger VALUES('factor','factor_mining','succeeded','2026-10-08T07:10Z','2026-10-08T07:11Z','2026-10-09T00:05+08:00',1,NULL,'{}');
        INSERT INTO kline_1d VALUES('A','2026-10-08',2,3,1,2,50,'2026-10-08 07:01:00');
        INSERT INTO kline_1d VALUES('B','20261008',2,3,1,2,50,'2026-10-08 09:01:00');
        INSERT INTO kline_1d VALUES('C','2026-10-08',2,1,1,2,50,'2026-10-08 07:01:00');
        INSERT INTO kline_1d VALUES('D','2026-10-08',2,3,1,2,50,'2026-10-10 07:01:00');
        INSERT INTO strategy_holdout_seals VALUES('due','2026-10-08','2026-08-01T00:00Z');
        INSERT INTO strategy_holdout_seals VALUES('later','2026-10-12','2026-09-01T00:00Z');
        """)
        summary = dict(
            event_source_status={
                "primary": {"status": "ok"},
                "extra": {"status": "available"},
                "broken": {"status": "ok", "incomplete": True},
            }
        )
        db.execute(
            "UPDATE factory_run_ledger SET summary_json=? WHERE run_id=?",
            (json.dumps(summary), "event"),
        )
    plan = dict(
        session="2026-10-08",
        frozen_at="2026-10-07T07:00Z",
        cutoff="2026-10-08T08:00Z",
        tasks={
            "event": "market_event_ingest",
            "factor": "factor_mining",
            "absent": "incubation",
        },
        codes=["A", "B", "C", "D", "E"],
        sources={
            "event": {
                "required": ["primary", "broken"],
                "auxiliary": ["extra"],
                "incomparable": [],
            }
        },
        batches={"one": {"d1": ["A"], "d2": ["B"]}},
        incidents={},
    )
    return path, plan


def report(path, plan, when="2026-10-08T17:00Z"):
    return measure(path, plan, digest(plan), when)


def test_measurement(snapshot):
    path, plan = snapshot
    before = path.read_bytes()
    result = report(path, plan)
    assert path.read_bytes() == before
    assert result["approval"] == "pending_approval" and result["compliant"] is None
    assert result["tasks"]["counts"] == {"partial": 1, "succeeded": 1, "missing": 1}
    assert result["tasks"]["retry_count"] == 1
    assert result["tasks"]["on_time"] == 0
    assert (
        result["tasks"]["by_factory"]["factor_mining"]["elapsed_seconds"]["p95"]
        == 32100
    )
    assert result["sources"]["required"]["available_rate"] == 0.5
    assert result["sources"]["auxiliary"]["available_rate"] == 1
    assert result["sources"]["incomparable"]["available_rate"] is None
    assert result["market"]["counts"] == {
        "on_time": 1,
        "late": 1,
        "invalid": 1,
        "future": 1,
        "missing": 1,
    }
    assert result["market"]["timely_rate"] == 0.2
    assert result["batches"]["one"]["missing_dispatch_ids"] == ["d1", "d2"]
    assert result["maturity"]["due"] == 1 and result["maturity"]["backlog"] == 1
    assert result["maturity"]["oldest_seconds"] == 36000
    assert result["maturity"]["awaiting_window"] == 1
    assert result["maturity"]["review_storage"] == "unavailable"
    earlier = report(path, plan, "2026-10-08T08:30Z")
    assert earlier["tasks"]["counts"].get("succeeded", 0) == 0
    assert earlier["market"]["counts"]["future"] == 2


def test_invalid_or_unfrozen_scope(snapshot):
    path, plan = snapshot
    with pytest.raises(ValueError, match="plan_digest"):
        measure(path, plan, "stale", "2026-10-09T00:00Z")
    for change in [
        dict(session="2026-10-07"),
        dict(session="2026-10-10"),
        dict(session="2028-01-03"),
        dict(frozen_at="2026-10-08T08:30Z"),
        dict(codes=["A", "A"]),
        dict(cutoff="2026-10-08T15:30"),
        dict(batches={"one": {"d": ["A"]}, "two": {"d": ["A"]}}),
        dict(
            sources={
                "event": {"required": ["x"], "auxiliary": ["x"], "incomparable": []}
            }
        ),
    ]:
        with pytest.raises(ValueError):
            report(path, plan | change)


def test_no_work_and_unavailable_storage(snapshot, tmp_path, capsys):
    path, plan = snapshot
    plan.update(tasks={}, batches={}, sources={}, codes=[])
    result = report(path, plan)
    assert (
        result["tasks"]["execution_rate"] is None
        and result["market"]["timely_rate"] is None
    )
    assert result["tasks"]["planned"] == 0
    data = tmp_path / "plan.json"
    data.write_text(json.dumps(plan))
    args = [
        str(path),
        str(data),
        "--digest",
        digest(plan),
        "--as-of",
        "2026-10-08T17:00Z",
    ]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == result
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE strategy_holdout_seals")
    assert report(path, plan)["maturity"]["backlog"] is None
    assert main([str(tmp_path / "absent"), *args[1:]]) == 1
    assert not (tmp_path / "absent").exists()


def test_recovery_requires_ledger_retry_after_observation(snapshot):
    path, plan = snapshot
    plan.update(
        task_key="idempotency_key", tasks={"scheduled": "factor_mining"}, sources={}
    )
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE factory_run_ledger ADD COLUMN idempotency_key TEXT")
        db.execute(
            "UPDATE factory_run_ledger SET idempotency_key='scheduled',attempt_count=2 WHERE run_id='factor'"
        )
    event = dict(
        run_id="factor",
        event_at="2026-10-08T07:10:15Z",
        observed_at="2026-10-08T07:10:30Z",
    )

    def read(**kwargs):
        result = measure(
            path, plan, digest(plan), "2026-10-08T17:00Z", {"scheduled": event | kwargs}
        )
        assert result["tasks"]["records"]["scheduled"]["run_id"] == "factor"
        return result["recovery"]["records"][0]

    assert read()["recovery_seconds"] == 32085
    assert read(observed_at="2026-10-08T07:12Z")["recovery_seconds"] is None
    with pytest.raises(ValueError, match="invalid_incident"):
        read(run_id="event")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE factory_run_ledger SET attempt_count=1 WHERE run_id='factor'"
        )
    assert read()["recovery_seconds"] is None


def test_future_receipts_and_reused_ids_do_not_count(snapshot):
    path, plan = snapshot
    plan["batches"] = {"first": {"d1": ["A"]}, "second": {"d2": ["B"]}}
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany(
            "INSERT INTO strategy_factory_dispatches VALUES(?, 'same','success','2026-10-08T07:05Z',?,'{}')",
            [("d1", "2026-10-08T07:30Z"), ("d2", "2026-10-08T10:00Z")],
        )
        for batch_id, shards in plan["batches"].items():
            for key, codes in shards.items():
                metadata = dict(
                    plan_digest=digest(plan), batch_id=batch_id, target_codes=codes
                )
                db.execute(
                    "UPDATE strategy_factory_dispatches SET metadata=? WHERE dispatch_id=?",
                    (json.dumps(metadata), key),
                )
    early = report(path, plan, "2026-10-08T09:00Z")
    assert early["daily_dispatch"]["missing_dispatch_ids"] == ["d2"]
    result = report(path, plan)
    assert result["daily_dispatch"]["excluded"] == {
        "d1": "reused_run_id",
        "d2": "reused_run_id",
    }
    assert all(b["confirmed_formal_count"] == 0 for b in result["batches"].values())


def test_clock_reversal_and_source_data_not_counted(snapshot):
    path, plan = snapshot
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE factory_run_ledger SET started_at='2026-10-08T06:00Z' WHERE run_id='event'"
        )
    result = report(path, plan)
    assert result["tasks"]["counts"]["clock_conflict"] == 1
    assert result["sources"]["required"]["counts"] == {"unknown": 2}


def test_sources_bind_actual_run_id(snapshot):
    path, plan = snapshot
    plan.update(
        task_key="idempotency_key",
        tasks={"event-plan": "market_event_ingest"},
        sources={"event-plan": plan["sources"]["event"]},
    )
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE factory_run_ledger ADD COLUMN idempotency_key TEXT")
        db.execute(
            "UPDATE factory_run_ledger SET idempotency_key='event-plan' WHERE run_id='event'"
        )
    row = report(path, plan)["sources"]["required"]["observations"][0]
    assert row["task_key"] == "event-plan" and row["run_id"] == "event"


@pytest.mark.asyncio
async def test_frozen_batch_round_trip_and_retries(snapshot, tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.cli.run_strategy_factory import StrategyFactoryRunner
    from strategy_factory.application.scheduling.frozen_batch import enqueue_batch
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from strategy_factory.cli import run_strategy_factory

    path = tmp_path / "offline.sqlite"
    plan = snapshot[1] | dict(
        tasks={},
        sources={},
        codes=[],
        batches={"one": {"d1": ["000001"], "d2": ["000002"]}},
    )
    db = SQLiteAdapter(path=path)
    now = datetime(2026, 10, 8, 7, 12, tzinfo=timezone.utc)

    async def submit(p=plan):
        return await enqueue_batch(db, p, digest(p), "one", now.isoformat())

    try:
        await db.initialize()
        assert await submit() == ["d1", "d2"]
        assert await submit() == ["d1", "d2"]
        different = plan | dict(batches={"one": {"d1": ["000003"], "d2": ["000002"]}})
        with pytest.raises(ValueError, match="dispatch_conflict"):
            await submit(different)
        runner = StrategyFactoryRunner()
        calls = []

        async def cycle(*, dispatch_id, target_codes, execution_mode):
            calls.append(dispatch_id)
            assert target_codes == plan["batches"]["one"][dispatch_id]
            return dict(
                status="success",
                run_id="cycle-" + dispatch_id,
                summary=dict(
                    dispatch_id=dispatch_id,
                    candidates_spawned=1,
                    recorded_candidate_count=1,
                    candidate_recording_complete=True,
                    formal_submission_count=1,
                    formal_incubation_count=1,
                    formal_acceptance_count=1,
                    requested_target_codes=target_codes,
                    covered_target_codes=target_codes,
                    missing_target_codes=[],
                    coverage_complete=True,
                    cycle_stage_statuses={
                        "backtest": "completed",
                        "submit": "completed",
                    },
                ),
            )

        kwargs = dict(db_provider=lambda: db)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(
                run_strategy_factory, "_timestamp", lambda: "2026-10-08T07:15:00+00:00"
            )
            for _ in range(2):
                claim = await runner._claim_queued_dispatch(kwargs)
                await runner._run_claimed(SimpleNamespace(run_once=cycle), claim)
                assert await submit() == ["d1", "d2"]
            assert await runner._claim_queued_dispatch(kwargs) is None
        assert sorted(calls) == ["d1", "d2"]
    finally:
        await db.close()
    daily = report(path, plan)["daily_dispatch"]
    assert daily["acceptance_complete"] and daily["confirmed_formal_count"] == 2
    assert not report(path, different)["daily_dispatch"]["acceptance_complete"]


@pytest.mark.asyncio
async def test_dispatch_clock_has_explicit_offset():
    from datetime import datetime
    from strategy_factory.application.scheduling.dispatch import DispatchQueue
    from strategy_factory.application.scheduling.policy import DispatchLimits
    from strategy_factory.application.factory_execution import FactoryExecutionMode
    from strategy_factory.contracts.evidence import instant

    queue = DispatchQueue(DispatchLimits(), lambda: datetime(2026, 10, 8, 15, 0))

    async def run(*args, **kwargs):
        return dict(status="failed")

    payload = await queue.enqueue(
        None,
        mode=FactoryExecutionMode.STOCK_FIRST_OBSERVE_SHADOW,
        engine="test",
        target_codes=["000001"],
        run=run,
    )
    await queue.tasks[payload["dispatch_id"]]
    row = await queue.get(None, payload["dispatch_id"])
    assert all(instant(row[k]) for k in ("requested_at", "started_at", "completed_at"))


@pytest.mark.asyncio
async def test_batch_conflict_cannot_leave_partial_queue(snapshot, tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.application.scheduling.frozen_batch import enqueue_batch

    db = SQLiteAdapter(path=tmp_path / "partial.sqlite")
    plan = snapshot[1] | dict(batches={"one": {"d1": ["000001"], "d2": ["000002"]}})
    try:
        await db.initialize()
        await db.create_strategy_factory_dispatch(
            dict(dispatch_id="d2", status="queued", metadata={"runner": "external"})
        )
        with pytest.raises(ValueError, match="dispatch_conflict"):
            await enqueue_batch(db, plan, digest(plan), "one", "2026-10-08T07:00Z")
        assert await db.get_strategy_factory_dispatch("d1") is None
        assert (await db.get_strategy_factory_dispatch("d2"))["metadata"] == {
            "runner": "external"
        }
    finally:
        await db.close()


def test_receipts_require_frozen_identity(snapshot):
    path, plan = snapshot
    fields = dict(plan_digest=digest(plan), batch_id="one", target_codes=["A"])
    for missing in fields:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM strategy_factory_dispatches")
            db.execute(
                "INSERT INTO strategy_factory_dispatches VALUES ('d1','r1','success','2026-10-08T07:05Z','2026-10-08T07:30Z',?)",
                (json.dumps({k: v for k, v in fields.items() if k != missing}),),
            )
        assert report(path, plan)["daily_dispatch"]["excluded"] == {
            "d1": "unbound_receipt"
        }
