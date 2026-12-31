import json
import sqlite3
from contextlib import closing
import pytest
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.cli.rehearse_factory import prepare
from strategy_factory.cli.compare_replay import KINDS, compare, main
from strategy_factory.contracts.evidence import digest


@pytest.fixture
def case(tmp_path):
    source = tmp_path / "source.db"
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE sample(id INTEGER)")
    plan = prepare(source, tmp_path / "old", tmp_path / "new", provider=SQLiteAdapter)
    days = ["2026-01-05", "2026-01-06"]
    work = dict(
        days=days,
        shards=[
            dict(day=d, key="a", old=f"job{i}", new=f"job{i}", target_codes=["000001"])
            for i, d in enumerate(days)
        ],
    )

    def export(side):
        return dict(
            side=side,
            ledger_keys={d: {k: ["a"] for k in KINDS[1:-1]} for d in days},
            version="build-" + side,
            workload_hash=digest(work),
            plan_hash=digest(plan),
            business_eligible=False,
            records={
                k: [dict(day=d, key="a", value={"n": 1}) for d in days] for k in KINDS
            },
        )

    old, new = export("old"), export("new")
    for run in (old, new):
        with closing(sqlite3.connect(plan["copies"][run["side"]]["path"])) as db, db:
            db.execute(
                "CREATE TABLE paper_trades(id TEXT PRIMARY KEY,trade_time TEXT,account_id TEXT,stock_code TEXT,trade_type TEXT,price REAL,quantity INTEGER,amount REAL,commission REAL)"
            )
            from strategy_factory.application.factory_execution import _stable_hash

            db.execute(
                "CREATE TABLE strategy_status_events(id INTEGER PRIMARY KEY,strategy_id TEXT,from_status TEXT,to_status TEXT,event_type TEXT,created_at TEXT,metadata TEXT)"
            )
            db.execute(
                "CREATE TABLE strategy_factory_run_artifacts(id INTEGER PRIMARY KEY,run_id TEXT,artifact_type TEXT,artifact_version TEXT,payload_json TEXT,payload_hash TEXT,created_at TEXT)"
            )
            db.execute(
                "CREATE TABLE strategy_factory_dispatches(dispatch_id TEXT PRIMARY KEY,run_id TEXT,status TEXT,execution_mode TEXT,requested_at TEXT,started_at TEXT,completed_at TEXT,error TEXT,metadata TEXT)"
            )
            db.execute(
                "CREATE TABLE strategy_factory_runs(run_id TEXT PRIMARY KEY,status TEXT,execution_mode TEXT,engine_version TEXT,completed_at TEXT,error TEXT,summary TEXT,artifact_refs TEXT)"
            )
            for i, d in enumerate(days):
                stamp = d + " 09:00:00"
                state = dict(
                    strategy_id="s",
                    from_status="draft",
                    to_status="pending",
                    event_type="status_change",
                    created_at=stamp,
                    metadata={},
                )
                db.execute(
                    "INSERT INTO strategy_status_events VALUES(?,?,?,?,?,?,?)",
                    (i, "s", "draft", "pending", "status_change", stamp, "{}"),
                )
                run["records"]["states"][i].update(key=str(i), value=state)
                run["ledger_keys"][d]["states"] = [str(i)]
                refs = []
                for kind, atype, payload in [
                    (
                        "candidates",
                        "candidate_artifact",
                        {"candidates": [{"candidate_id": "c"}]},
                    ),
                    (
                        "certificates",
                        "tradeability_certificate",
                        {"certificate_id": "cert", "candidate_id": "c"},
                    ),
                ]:
                    rid = "run" + str(i)
                    key = (
                        rid
                        if kind == "candidates"
                        else json.dumps([rid, "cert"], separators=(",", ":"))
                    )
                    db.execute(
                        "INSERT INTO strategy_factory_run_artifacts(run_id,artifact_type,artifact_version,payload_json,payload_hash,created_at) VALUES(?,?,?,?,?,?)",
                        (
                            rid,
                            atype,
                            "v1",
                            json.dumps(payload),
                            _stable_hash(payload),
                            stamp,
                        ),
                    )
                    run["records"][kind][i].update(
                        key=key,
                        value=dict(
                            run_id=rid,
                            artifact_type=atype,
                            artifact_version="v1",
                            created_at=stamp,
                            payload=payload,
                        ),
                    )
                    run["ledger_keys"][d][kind] = [key]
                    refs.append(
                        dict(
                            artifact_type=atype,
                            artifact_version="v1",
                            payload_hash=_stable_hash(payload),
                        )
                    )
                dispatch = f"job{i}"
                shard = dict(
                    dispatch_id=dispatch,
                    run_id=rid,
                    target_codes=["000001"],
                    execution_mode="legacy_primary",
                )
                summary = dict(
                    dispatch_id=dispatch,
                    requested_target_codes=["000001"],
                    covered_target_codes=["000001"],
                    missing_target_codes=[],
                    coverage_complete=True,
                    candidates_spawned=1,
                    formal_submission_count=0,
                    formal_acceptance_count=None,
                )
                fields = dict(
                    summary,
                    result_status="success_observe_only",
                    technical_success=True,
                    product_success=False,
                    product_reason="success_observe_only",
                )
                del fields["dispatch_id"]
                receipt = dict(
                    fields,
                    accepted=True,
                    shard_hash=digest(shard),
                    engine_version="engine1",
                )
                meta = dict(fields, target_codes=["000001"], artifact_refs=refs)
                db.execute(
                    "INSERT INTO strategy_factory_dispatches VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        dispatch,
                        rid,
                        "success",
                        "legacy_primary",
                        stamp,
                        stamp,
                        stamp,
                        None,
                        json.dumps(meta),
                    ),
                )
                db.execute(
                    "INSERT INTO strategy_factory_runs VALUES(?,?,?,?,?,?,?,?)",
                    (
                        rid,
                        "success_observe_only",
                        "legacy_primary",
                        "engine1",
                        stamp,
                        None,
                        json.dumps(summary),
                        json.dumps(refs),
                    ),
                )
                run["records"]["shards"][i]["value"] = shard
                run["records"]["receipts"][i]["value"] = receipt
            for i, row in enumerate(run["records"]["fills"]):
                row["key"] = str(i)
                run["ledger_keys"][row["day"]]["fills"] = [str(i)]
                row["value"] = dict(
                    trade_time=row["day"] + " 10:00:00",
                    account_id="paper",
                    stock_code="synthetic",
                    trade_type="buy",
                    price=2.0,
                    quantity=5,
                    amount=10.0,
                    commission=0.1,
                )
                db.execute(
                    "INSERT INTO paper_trades VALUES(?,?,?,?,?,?,?,?,?)",
                    (str(i), *row["value"].values()),
                )
    return plan, work, old, new


def test_retry_and_repair(case):
    rows = case[-1]["records"]
    rows["shards"] *= 2
    missing = rows["receipts"].pop()
    result = compare(*case)
    assert result["counts"]["new"]["shards"] == 2 and not result["reconciled"]
    assert result["missing"] == [
        dict(side="new", kind="receipts", day=missing["day"], key="a")
    ]
    assert not compare(*case, {result["changes"][0]["ref"]: "known"})["reconciled"]
    rows["receipts"].extend([missing, missing])
    result = compare(*case)
    assert (
        result["reconciled"]
        and result["counts"]["new"]["receipts"] == 2
        and result["business_accepted"] == 0
    )


@pytest.mark.parametrize("kind", KINDS)
def test_bound_difference(case, kind):
    row = case[-1]["records"][kind][0]
    change_value(case, kind, row, 2)
    if kind == "shards":
        case[-1]["records"]["receipts"][0]["value"]["shard_hash"] = digest(row["value"])
    result = compare(*case)
    assert not result["reconciled"]
    notes = {c["ref"]: "reviewed rounding change" for c in result["changes"]}
    assert compare(*case, notes)["reconciled"]
    change_value(case, kind, row, 3)
    if kind == "shards":
        case[-1]["records"]["receipts"][0]["value"]["shard_hash"] = digest(row["value"])
    with pytest.raises(ValueError, match="stale"):
        compare(*case, notes)


def test_missing_both(case):
    for run in case[2:]:
        run["records"]["receipts"].clear()
    result = compare(*case)
    assert len(result["missing"]) == 4 and not result["reconciled"]


def test_conflict(case):
    rows = case[-1]["records"]["fills"]
    rows.append(dict(rows[0], value={"n": 2}))
    with pytest.raises(ValueError, match="conflicting"):
        compare(*case)


def test_cli(case, tmp_path):
    args = []
    for i, obj in enumerate(case):
        path = tmp_path / f"{i}.json"
        path.write_text(json.dumps(obj))
        args.append(str(path))
    assert main(args) == 0
    case[-1]["records"]["states"].clear()
    path.write_text(json.dumps(case[-1]))
    assert main(args) == 2
    path.write_text("明细缺失")
    assert main(args) == 1


@pytest.mark.parametrize(
    "change", [{"accepted": False}, {"accepted": 1}, {"shard_hash": "other"}]
)
def test_same_invalid_receipt_blocks_both_sides(case, change):
    for run in case[2:]:
        run["records"]["receipts"][0]["value"].update(change)
    with pytest.raises(ValueError, match="unconfirmed_shard"):
        compare(*case)


@pytest.mark.parametrize("kind", ["candidates", "certificates", "fills", "states"])
def test_shared_omission(case, kind):
    for run in case[2:]:
        run["records"][kind].pop()
    result = compare(*case)
    assert not result["reconciled"] and len(result["missing"]) == 2


def test_explicit_no_fills(case):
    for run in case[2:]:
        with closing(sqlite3.connect(case[0]["copies"][run["side"]]["path"])) as db, db:
            db.execute("DELETE FROM paper_trades")
        run["records"]["fills"].clear()
        for entries in run["ledger_keys"].values():
            entries["fills"] = []
    assert compare(*case)["reconciled"]


@pytest.mark.parametrize(
    "fault", ["day", "kind", "duplicate", "extra", "absent", "empty_object"]
)
def test_invalid_ledger(case, fault):
    run = case[-1]
    day = case[1]["days"][0]
    entries = run["ledger_keys"][day]
    if fault == "day":
        del run["ledger_keys"][day]
    elif fault == "kind":
        del entries["states"]
    elif fault == "duplicate":
        entries["fills"] *= 2
    elif fault == "extra":
        entries["fills"] = []
    elif fault == "empty_object":
        run["records"]["fills"] = {}
    else:
        del run["ledger_keys"]
    with pytest.raises(ValueError):
        compare(*case)


def test_explanation_cannot_waive_omission(case):
    case[-1]["records"]["fills"].pop()
    ref = compare(*case)["changes"][0]["ref"]
    assert not compare(*case, {ref: "delay"})["reconciled"]


def change_value(case, kind, row, n):
    if kind in ("states", "candidates", "certificates"):
        with closing(sqlite3.connect(case[0]["copies"]["new"]["path"])) as db, db:
            if kind == "states":
                row["value"]["metadata"] = {"n": n}
                db.execute(
                    "UPDATE strategy_status_events SET metadata=? WHERE id=?",
                    (json.dumps({"n": n}), row["key"]),
                )
            else:
                row["value"]["artifact_version"] = str(n)
                db.execute(
                    "UPDATE strategy_factory_run_artifacts SET artifact_version=? WHERE run_id=? AND artifact_type=?",
                    (str(n), row["value"]["run_id"], row["value"]["artifact_type"]),
                )
                rid = row["value"]["run_id"]
                refs = json.loads(
                    db.execute(
                        "SELECT artifact_refs FROM strategy_factory_runs WHERE run_id=?",
                        (rid,),
                    ).fetchone()[0]
                )
                for ref in refs:
                    if ref["artifact_type"] == row["value"]["artifact_type"]:
                        ref["artifact_version"] = str(n)
                db.execute(
                    "UPDATE strategy_factory_runs SET artifact_refs=? WHERE run_id=?",
                    (json.dumps(refs), rid),
                )
                db.execute(
                    "UPDATE strategy_factory_dispatches SET metadata=json_set(metadata,'$.artifact_refs',json(?)) WHERE run_id=?",
                    (json.dumps(refs), rid),
                )
        return
    if kind in ("receipts", "shards"):
        with closing(sqlite3.connect(case[0]["copies"]["new"]["path"])) as db, db:
            if kind == "receipts":
                row["value"]["engine_version"] = f"engine{n}"
                db.execute(
                    "UPDATE strategy_factory_runs SET engine_version=? WHERE run_id='run0'",
                    (f"engine{n}",),
                )
            else:
                mode = "v2_primary" if n == 2 else "stock_first_observe_primary"
                row["value"]["execution_mode"] = mode
                db.execute(
                    "UPDATE strategy_factory_runs SET execution_mode=? WHERE run_id='run0'",
                    (mode,),
                )
                db.execute(
                    "UPDATE strategy_factory_dispatches SET execution_mode=? WHERE run_id='run0'",
                    (mode,),
                )
        return
    row["value"]["commission"] = float(n)
    with closing(sqlite3.connect(case[0]["copies"]["new"]["path"])) as db, db:
        db.execute("UPDATE paper_trades SET commission=? WHERE id=?", (n, row["key"]))


def test_both_exports_and_manifests_omit_same_trade(case):
    for run in case[2:]:
        omitted = run["records"]["fills"].pop()
        run["ledger_keys"][omitted["day"]]["fills"] = []
    result = compare(*case)
    assert not result["reconciled"] and len(result["missing"]) == 2


def test_identical_fake_amount_rejected(case):
    for run in case[2:]:
        run["records"]["fills"][0]["value"]["amount"] = 0
    with pytest.raises(ValueError, match="paper_fill_mismatch"):
        compare(*case)


def test_no_write_to_paper_copies(case):
    from pathlib import Path

    files = [Path(c["path"]) for c in case[0]["copies"].values()]
    before = [p.read_bytes() for p in files]
    assert compare(*case)["reconciled"]
    assert before == [p.read_bytes() for p in files]


@pytest.mark.parametrize("kind", ["states", "candidates", "certificates"])
def test_native_ledger_gap(case, kind):
    for run in case[2:]:
        row = run["records"][kind].pop()
        run["ledger_keys"][row["day"]][kind] = []
    report = compare(*case)
    assert not report["reconciled"] and len(report["missing"]) == 2


def test_damaged_artifact(case):
    with closing(sqlite3.connect(case[0]["copies"]["old"]["path"])) as db, db:
        db.execute("UPDATE strategy_factory_run_artifacts SET payload_hash='bad'")
    with pytest.raises(ValueError, match="invalid_artifact_payload"):
        compare(*case)


def test_real_candidate_contract_beyond_preview():
    from strategy_factory.contracts.research_plane_contract import (
        build_candidate_artifact,
    )
    from strategy_factory.cli.compare_replay import candidate_index

    candidates = [
        dict(candidate_id=str(i), params={"window": i + 1}) for i in range(13)
    ]

    def index():
        payload = build_candidate_artifact(candidates)
        assert len(payload["candidate_briefs"]) == 12
        return candidate_index(
            dict(
                candidates=[
                    dict(day="2026-01-05", value=dict(run_id="r", payload=payload))
                ],
                certificates=[],
            )
        )

    before = index()
    assert len(before) == 13
    candidates[-1]["params"]["window"] = 99
    after = index()
    assert [key for key in before if before[key] != after[key]] == [
        ("2026-01-05", '["r","12"]')
    ]
    candidates[-1]["candidate_id"] = "1"
    with pytest.raises(ValueError, match="duplicate_candidate"):
        index()


@pytest.mark.parametrize("fault", ["truncated", "count", "orphan"])
def test_candidate_linkage(case, fault):
    from pathlib import Path
    from strategy_factory.cli.compare_replay import read_ledgers, candidate_index

    rows = read_ledgers(Path(case[0]["copies"]["new"]["path"]), case[1]["days"])
    payload = rows["candidates"][0]["value"]["payload"]
    if fault == "truncated":
        payload["candidate_briefs"] = payload.pop("candidates")
    if fault == "count":
        payload["candidate_count"] = 2
    if fault == "orphan":
        rows["certificates"][0]["value"]["payload"]["candidate_id"] = "missing"
    with pytest.raises(ValueError):
        candidate_index(rows)


def map_runs(case):
    plan, work, old, new = case
    work["run_pairs"] = [
        dict(day=d, key="batch", old=f"run{i}", new=f"other{i}")
        for i, d in enumerate(work["days"])
    ]
    with closing(sqlite3.connect(plan["copies"]["new"]["path"])) as db, db:
        for pair in work["run_pairs"]:
            db.execute(
                "UPDATE strategy_factory_run_artifacts SET run_id=? WHERE run_id=?",
                (pair["new"], pair["old"]),
            )
            db.execute(
                "UPDATE strategy_factory_runs SET run_id=? WHERE run_id=?",
                (pair["new"], pair["old"]),
            )
            db.execute(
                "UPDATE strategy_factory_dispatches SET run_id=? WHERE run_id=?",
                (pair["new"], pair["old"]),
            )
    for shard, receipt, pair in zip(
        new["records"]["shards"],
        new["records"]["receipts"],
        work["run_pairs"],
        strict=True,
    ):
        shard["value"]["run_id"] = pair["new"]
        receipt["value"]["shard_hash"] = digest(shard["value"])
    for kind in ("candidates", "certificates"):
        for row, pair in zip(new["records"][kind], work["run_pairs"], strict=True):
            row["key"] = row["key"].replace(pair["old"], pair["new"])
            row["value"]["run_id"] = pair["new"]
            new["ledger_keys"][row["day"]][kind] = [row["key"]]
    old["workload_hash"] = new["workload_hash"] = digest(work)


def test_explicit_mapping_preserves_payload_differences(case):
    map_runs(case)
    assert compare(*case)["reconciled"]
    change_value(case, "candidates", case[-1]["records"]["candidates"][0], 2)
    report = compare(*case)
    assert not report["reconciled"] and len(report["changes"]) == 1
    assert report["changes"][0]["key"] == "batch"


@pytest.mark.parametrize("fault", ["duplicate", "missing", "wrong_day", "empty"])
def test_reject_incomplete_mapping(case, fault):
    map_runs(case)
    pairs = case[1]["run_pairs"]
    if fault == "duplicate":
        pairs[1]["new"] = pairs[0]["new"]
    if fault == "missing":
        pairs.pop()
    if fault == "wrong_day":
        pairs[0]["new"], pairs[1]["new"] = pairs[1]["new"], pairs[0]["new"]
    if fault == "empty":
        pairs.clear()
    for run in case[2:]:
        run["workload_hash"] = digest(case[1])
    with pytest.raises(ValueError, match="run_pair"):
        compare(*case)


@pytest.mark.parametrize(
    "stamp,expected",
    [
        ("2026-01-05 15:59:59.999999", "2026-01-05"),
        ("2026-01-05 16:00:00", "2026-01-06"),
        ("2026-01-05T16:00:00Z", "2026-01-06"),
        ("2026-01-06T00:15:00+09:00", "2026-01-05"),
        ("2026-01-05T23:55:00+08:00", "2026-01-05"),
    ],
)
def test_market_midnight(stamp, expected):
    from datetime import timezone
    from strategy_factory.cli.compare_replay import _market_day

    assert _market_day(stamp, timezone.utc) == expected


def test_copy_dates_before_filter(case):
    from pathlib import Path
    from strategy_factory.cli.compare_replay import read_ledgers

    path = Path(case[0]["copies"]["new"]["path"])
    stamp = "2026-01-04 16:15:00"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE strategy_factory_run_artifacts SET created_at=? WHERE run_id=?",
            (stamp, "run0"),
        )
        db.execute(
            "UPDATE strategy_status_events SET created_at=? WHERE id=0", (stamp,)
        )
        db.execute("UPDATE paper_trades SET trade_time=? WHERE id=?", (stamp, "0"))
    days = {"2026-01-05"}
    local = read_ledgers(path, days)
    assert local["fills"] == []
    utc = read_ledgers(path, days, fill_timezone="UTC")
    for kind, records in utc.items():
        assert len(records) == 1 and records[0]["day"] == "2026-01-05"
        assert (
            records[0]["value"]["trade_time" if kind == "fills" else "created_at"]
            == stamp
        )
    with pytest.raises(ValueError, match="invalid_fill_timezone"):
        read_ledgers(path, days, fill_timezone="local")


def test_timezone_workload_catches_hidden_trade(case):
    case[1]["fill_timezone"] = "UTC"
    for run in case[2:]:
        run["workload_hash"] = digest(case[1])
        with closing(sqlite3.connect(case[0]["copies"][run["side"]]["path"])) as db, db:
            db.execute(
                "INSERT INTO paper_trades SELECT 'late','2026-01-04 23:40:00',account_id,stock_code,trade_type,price,quantity,amount,commission FROM paper_trades WHERE id='0'"
            )
    report = compare(*case)
    assert not report["reconciled"] and len(report["missing"]) == 2
    assert all(
        r["key"] == "late" and r["day"] == "2026-01-05" for r in report["missing"]
    )


@pytest.mark.parametrize(
    "days,error",
    [
        (["2026-10-01"], "closed_market_day"),
        (["2026-10-10"], "closed_market_day"),
        (["2026-01-05", "2026-01-07"], "missing_market_day"),
        (["2028-01-03"], "unverified_calendar_year"),
    ],
)
def test_replay_calendar_gate(case, days, error):
    case[1]["days"] = days
    with pytest.raises(ValueError, match=error):
        compare(*case)


def test_reopening_after_holiday():
    from strategy_factory.cli.compare_replay import _validate_sessions

    _validate_sessions(["2026-09-30", "2026-10-08", "2026-10-09", "2026-10-12"])


def test_weekend_trade_not_silently_filtered(case):
    from pathlib import Path
    from strategy_factory.cli.compare_replay import read_ledgers

    path = Path(case[0]["copies"]["old"]["path"])
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE paper_trades SET trade_time='2026-01-10 11:30:00' WHERE id='0'"
        )
    with pytest.raises(ValueError, match="off_schedule_fill"):
        read_ledgers(path, {"2026-01-09", "2026-01-12"})


def test_historical_run_dates_before_filter(case):
    map_runs(case)
    case[1]["historical_replay"] = True
    stamp = "2026-12-29 03:00:00"
    for run in case[2:]:
        run["workload_hash"] = digest(case[1])
        with closing(sqlite3.connect(case[0]["copies"][run["side"]]["path"])) as db, db:
            db.execute(
                "UPDATE strategy_factory_run_artifacts SET created_at=?", (stamp,)
            )
            for kind in ("candidates", "certificates"):
                for row in run["records"][kind]:
                    row["value"]["created_at"] = stamp
            for i, row in enumerate(run["records"]["states"]):
                meta = {"factory_run_id": case[1]["run_pairs"][i][run["side"]]}
                db.execute(
                    "UPDATE strategy_status_events SET created_at=?,metadata=? WHERE id=?",
                    (stamp, json.dumps(meta), i),
                )
                row["value"].update(created_at=stamp, metadata=meta)
    report = compare(*case)
    assert report["reconciled"] and report["counts"]["new"]["states"] == 2
    for run in case[2:]:
        row = run["records"]["states"].pop()
        run["ledger_keys"][row["day"]]["states"] = []
    report = compare(*case)
    assert len(report["missing"]) == 2 and not report["reconciled"]


def test_historical_missing_mapping(case):
    case[1]["historical_replay"] = True
    for run in case[2:]:
        run["workload_hash"] = digest(case[1])
    with pytest.raises(ValueError, match="historical_run_pairs"):
        compare(*case)


@pytest.mark.parametrize("kind", ["receipts", "shards"])
def test_disallow_mutually_consistent_fabricated_dispatches(case, kind):
    for export in case[2:]:
        records = export["records"]
        records[kind][0]["value"]["formal_acceptance_count"] = 77
        records["receipts"][0]["value"]["shard_hash"] = digest(
            records["shards"][0]["value"]
        )
    with pytest.raises(ValueError, match="dispatch_ledger_mismatch"):
        compare(*case)


@pytest.mark.parametrize(
    "mutation",
    [
        "DROP TABLE strategy_factory_dispatches",
        "DELETE FROM strategy_factory_runs WHERE run_id='run0'",
        "UPDATE strategy_factory_dispatches SET status='running' WHERE dispatch_id='job0'",
        "UPDATE strategy_factory_dispatches SET run_id='run1' WHERE dispatch_id='job0'",
        "UPDATE strategy_factory_runs SET status='failed' WHERE run_id='run0'",
        "UPDATE strategy_factory_runs SET summary=json_set(summary,'$.dispatch_id','other')",
        "UPDATE strategy_factory_runs SET summary=json_set(summary,'$.formal_acceptance_count',77)",
        "UPDATE strategy_factory_dispatches SET metadata=json_set(metadata,'$.target_codes[0]','000002')",
        "UPDATE strategy_factory_dispatches SET metadata=json_set(metadata,'$.technical_success',1)",
        "UPDATE strategy_factory_dispatches SET metadata=json_set(metadata,'$.product_success',json('true'))",
        "UPDATE strategy_factory_runs SET artifact_refs='[]'",
        "UPDATE strategy_factory_dispatches SET completed_at='2026-01-01 00:00:00'",
        "INSERT INTO strategy_factory_dispatches SELECT 'extra', run_id,status,execution_mode,requested_at,started_at,completed_at,error,metadata FROM strategy_factory_dispatches WHERE dispatch_id='job0'",
    ],
)
def test_replay_refuses_unbound_receipt(case, mutation):
    with closing(sqlite3.connect(case[0]["copies"]["old"]["path"])) as db, db:
        db.execute(mutation)
    with pytest.raises(ValueError, match="dispatch_|unconfirmed_shard"):
        compare(*case)


def test_schedule_rejects_duplicate_native_dispatch(case):
    case[1]["shards"][1]["new"] = "job0"
    for export in case[2:]:
        export["workload_hash"] = digest(case[1])
    with pytest.raises(ValueError, match="dispatch_schedule"):
        compare(*case)


def test_replay_refuses_absent_native_artifact_on_both_sides(case):
    for export in case[2:]:
        with (
            closing(sqlite3.connect(case[0]["copies"][export["side"]]["path"])) as db,
            db,
        ):
            db.execute(
                "DELETE FROM strategy_factory_run_artifacts WHERE artifact_type='tradeability_certificate'"
            )
        export["records"]["certificates"] = []
        for day in case[1]["days"]:
            export["ledger_keys"][day]["certificates"] = []
    with pytest.raises(ValueError, match="dispatch_artifact"):
        compare(*case)


def test_explicit_native_dispatch_mapping(case):
    plan, work, old, new = case
    work["shards"][0]["new"] = "replacement"
    old["workload_hash"] = new["workload_hash"] = digest(work)
    with closing(sqlite3.connect(plan["copies"]["new"]["path"])) as db, db:
        db.execute(
            "UPDATE strategy_factory_dispatches SET dispatch_id='replacement' WHERE dispatch_id='job0'"
        )
        db.execute(
            "UPDATE strategy_factory_runs SET summary=json_set(summary,'$.dispatch_id','replacement') WHERE run_id='run0'"
        )
    with pytest.raises(ValueError, match="dispatch_ledger_mismatch"):
        compare(*case)
    shard = new["records"]["shards"][0]["value"]
    shard["dispatch_id"] = "replacement"
    new["records"]["receipts"][0]["value"]["shard_hash"] = digest(shard)
    assert compare(*case)["reconciled"]


def test_export_is_native_and_never_claims_business_eligibility(case, tmp_path, capsys):
    from strategy_factory.cli import export_replay

    plan, work, old, new = case
    inputs = []
    for key, data in [("plan", plan), ("workload", work)]:
        path = tmp_path / f"{key}.json"
        path.write_text(json.dumps(data))
        inputs.append(str(path))
    for export in (old, new):
        path = tmp_path / (export["side"] + ".json")
        args = [*inputs, export["side"], export["version"], str(path)]
        assert export_replay.main(args) == 0
        assert "000001" not in capsys.readouterr().out
        assert json.loads(path.read_bytes()) == export
        before = path.read_bytes()
        assert export_replay.main(args) == 1
        assert path.read_bytes() == before
    assert (
        compare(
            plan,
            work,
            *(
                json.loads((tmp_path / f"{side}.json").read_bytes())
                for side in ("old", "new")
            ),
        )["business_accepted"]
        == 0
    )


@pytest.mark.parametrize(
    "field", ["strategy_id", "source_order_id", "signal_id", "position_id"]
)
def test_native_trade_lineage_is_part_of_replay(case, field):
    from strategy_factory.cli.export_replay import export

    plan, work, *_ = case
    for side in ("old", "new"):
        with closing(sqlite3.connect(plan["copies"][side]["path"])) as db, db:
            db.execute(f"ALTER TABLE paper_trades ADD COLUMN {field} TEXT")
            db.execute(f"UPDATE paper_trades SET {field}=?", (side,))
    old, new = [export(plan, work, side, side) for side in ("old", "new")]
    result = compare(plan, work, old, new)
    assert not result["reconciled"]
    assert {item["kind"] for item in result["changes"]} == {"fills"}
    assert len(result["changes"]) == len(new["records"]["fills"]) > 0
    for run in (old, new):
        for fill in run["records"]["fills"]:
            del fill["value"][field]
    with pytest.raises(ValueError, match="paper_fill_mismatch"):
        compare(plan, work, old, new)


def test_trade_link_schema_gap_differs_from_null(case):
    from strategy_factory.cli.export_replay import export

    plan, work, *_ = case
    with closing(sqlite3.connect(plan["copies"]["new"]["path"])) as db, db:
        db.execute("ALTER TABLE paper_trades ADD COLUMN position_id TEXT")
        db.execute("ALTER TABLE paper_trades ADD COLUMN unrelated TEXT")
    old, new = [export(plan, work, side, side) for side in ("old", "new")]
    assert "position_id" not in old["records"]["fills"][0]["value"]
    value = new["records"]["fills"][0]["value"]
    assert value["position_id"] is None and "unrelated" not in value
    result = compare(plan, work, old, new)
    assert not result["reconciled"] and result["changes"]
    notes = {item["ref"]: "legacy column absent" for item in result["changes"]}
    assert compare(plan, work, old, new, notes)["reconciled"]
    with closing(sqlite3.connect(plan["copies"]["new"]["path"])) as db, db:
        db.execute("UPDATE paper_trades SET position_id='position-1'")
    with pytest.raises(ValueError, match="paper_fill_mismatch"):
        compare(plan, work, old, new, notes)
    with pytest.raises(ValueError, match="stale_explanation"):
        compare(plan, work, old, export(plan, work, "new", "new"), notes)


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("UPDATE paper_orders SET account_id='other'", "replay_order_binding"),
        ("DELETE FROM paper_orders", "replay_order_identity"),
        ("UPDATE paper_trades SET source_order_id='00'", "replay_order_identity"),
        (
            "INSERT INTO paper_trades SELECT 'extra',trade_time,account_id,stock_code,trade_type,price,quantity,amount,commission,source_order_id FROM paper_trades LIMIT 1",
            "replay_order_overfill",
        ),
    ],
)
def test_shared_wrong_order_rejected(case, mutation, error):
    from strategy_factory.cli.export_replay import export

    plan, work, *_ = case
    for side in ("old", "new"):
        with closing(sqlite3.connect(plan["copies"][side]["path"])) as db, db:
            db.execute("ALTER TABLE paper_trades ADD COLUMN source_order_id TEXT")
            db.execute("UPDATE paper_trades SET source_order_id=id")
            db.execute(
                "CREATE TABLE paper_orders(id INTEGER PRIMARY KEY, account_id TEXT, code TEXT, direction TEXT, shares INTEGER)"
            )
            db.execute(
                "INSERT INTO paper_orders SELECT id,account_id,stock_code,trade_type,quantity FROM paper_trades"
            )
    old, new = [export(plan, work, side, side) for side in ("old", "new")]
    report = compare(plan, work, old, new)
    assert report["reconciled"] and report["incomplete_trade_links"]["old"]
    for side in ("old", "new"):
        with closing(sqlite3.connect(plan["copies"][side]["path"])) as db, db:
            db.execute(mutation)
    with pytest.raises(ValueError, match=error):
        compare(plan, work, old, new)
    for side in ("old", "new"):
        with pytest.raises(ValueError, match=error):
            export(plan, work, side, side)


@pytest.mark.parametrize("prior", [True, False])
def test_order_quantity_across_replay_boundary(case, prior):
    from strategy_factory.cli.export_replay import export

    plan, work, *_ = case
    path = plan["copies"]["old"]["path"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE paper_trades ADD COLUMN source_order_id TEXT")
        db.execute("UPDATE paper_trades SET source_order_id=id")
        db.execute(
            "CREATE TABLE paper_orders(id INTEGER PRIMARY KEY, account_id TEXT, code TEXT, direction TEXT, shares INTEGER)"
        )
        db.execute(
            "INSERT INTO paper_orders SELECT id,account_id,stock_code,trade_type,quantity*2 FROM paper_trades"
        )
        stamp = "2025-12-31T15:59:59Z" if prior else "2026-01-06T16:00:00Z"
        db.execute(
            "INSERT INTO paper_trades SELECT 'outside',?,account_id,stock_code,trade_type,price,quantity,amount,commission,source_order_id FROM paper_trades WHERE id='0'",
            (stamp,),
        )
    first = export(plan, work, "old", "v1")
    assert all(row["key"] != "outside" for row in first["records"]["fills"])
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE paper_orders SET shares=shares-1 WHERE id=0")
    if prior:
        with pytest.raises(ValueError, match="replay_order_overfill"):
            export(plan, work, "old", "v1")
    else:
        assert export(plan, work, "old", "v1") == first
