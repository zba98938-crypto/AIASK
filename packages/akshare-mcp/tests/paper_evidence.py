"""Build and independently verify isolated P8 and S10-06 controls from source.

Never takes an existing database as input to the writer. All replay writes are
confined to freshly generated synthetic data. A readback never grants admission.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[3]
for package in ("aiask-quant-core", "strategy-factory", "akshare-mcp"):
    sys.path.insert(0, str(ROOT / "packages" / package / "src"))

from aiask_quant_core.testing import hermetic  # noqa: E402

hermetic.install()
os.environ["STRATEGY_FACTORY_FORWARD_RETURN_PROVIDER_REFRESH_ENABLED"] = "0"

from strategy_factory.cli.trace_paper import trace  # noqa: E402
from strategy_factory.cli.upgrade_factory_schema import _copy, _read  # noqa: E402

from strategy_factory.contracts.release_pause import PAUSE_KEY, pause, resume  # noqa: E402

KINDS = ("event", "factor")
SNAPSHOTS = ("pending.db", "committed.db", "restored.db", "paper.db")
FILES = (*SNAPSHOTS, "sessions.json", "recovery.json", "lineage.json")
SIGNAL_DAY = date(2026, 6, 1)
SETTLE_DAY = date(2026, 6, 2)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write(path, obj):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(obj, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")


def read(path):
    return json.loads(path.read_bytes())


def checksum(path):
    require(path.is_file() and not path.is_symlink(), "missing_or_linked_artifact")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def freeze(source, target):
    require(not target.exists(), "existing_snapshot")
    with _read(source) as db:
        _copy(db, target)
    # Publish self-contained files with no dependency on mutable sidecars.
    with closing(sqlite3.connect(target)) as db:
        require(
            db.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",),
            "failed_to_seal_copy",
        )


def point_at(path):
    for key in ("AIASK_SQLITE_PATH", "AKSHARE_MCP_SQLITE_PATH"):
        os.environ[key] = str(path.resolve())


def ledger(path):
    """Compare durable business records, never just the aggregate cash balance."""
    with _read(path) as db:
        db.execute("BEGIN")
        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], "corrupt_db")
        records = {}
        for table in (
            "paper_orders",
            "paper_trades",
            "strategy_trade_position_fills",
            "strategy_trade_positions",
            "paper_positions",
            "paper_accounts",
            "strategy_signals",
            "strategy_incubation_accounts",
            "paper_nav",
            "strategies",
            "strategy_factory_runs",
            "strategy_factory_dispatches",
            "strategy_promotion_reviews",
            "strategy_status_events",
        ):
            cursor = db.execute(f"SELECT * FROM {table} ORDER BY rowid")
            fields = [col[0] for col in cursor.description]
            records[table] = [{k: v for k, v in zip(fields, row)} for row in cursor]
    return records


async def settle(path, kind, *, terminate):
    point_at(path)
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from akshare_mcp.services.incubation import StrategyIncubationService
    from strategy_factory.api.runtime import register_factory_schema

    register_factory_schema()
    db = SQLiteAdapter(path=path)
    await db.initialize()
    try:
        strategy = await db.get_strategy("control-" + kind)
        service = StrategyIncubationService()
        if not terminate:
            sync = await service.sync_signals_to_orders(db, strategy, SIGNAL_DAY)
        result = await service.settle_orders(db, strategy, signal_date=SETTLE_DAY)
        if terminate:
            require(result["filled_count"] == 1, "expected_one_fill")
            # The parent must recover without a reply or an orderly adapter close.
            os._exit(73)
        return sync["created_count"], result["filled_count"]
    finally:
        await db.close()


async def stop_admission(path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.application.factory_execution import FactoryExecutionMode
    from strategy_factory.application.scheduling.dispatch import DispatchQueue
    from strategy_factory.application.scheduling.policy import DispatchLimits
    from strategy_factory.infrastructure.factory_repository import FactoryRepository

    queue = DispatchQueue(DispatchLimits(), lambda: datetime.now(timezone.utc))
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    point_at(path)
    db = SQLiteAdapter(path=path)
    await db.initialize()
    repo = FactoryRepository(db)

    async def runner(repository, *, dispatch_id, **kwargs):
        calls.append(dispatch_id)
        entered.set()
        await release.wait()
        row = await repository.get_strategy_factory_dispatch(dispatch_id)
        require(row["status"] == "running", "missing_running_receipt")
        return dict(
            status="success",
            run_id="drain-" + dispatch_id,
            summary=dict(dispatch_id=dispatch_id, read_only=True),
        )

    async def submit():
        return await queue.enqueue(
            repo,
            mode=FactoryExecutionMode.LEGACY_PRIMARY,
            engine="v2",
            target_codes=[],
            run=runner,
        )

    try:
        first = (await submit())["dispatch_id"]
        await asyncio.wait_for(entered.wait(), timeout=10)
        second = (await submit())["dispatch_id"]
        tasks = list(queue.tasks.values())
        require(
            queue.active_ids() == [first, second] and list(queue.running) == [first],
            "missing_dispatch_backlog",
        )
        marker = await pause(db, "reconcile")
        await queue.close_admission()
        try:
            await submit()
        except RuntimeError as exc:
            require(str(exc) == "factory scheduler closed", "unexpected_stop_reason")
        else:
            raise ValueError("admitted_while_paused")
        release.set()
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True), timeout=10
        )
        require(
            calls == [first]
            and not queue.active_ids()
            and not queue.running
            and queue.latest_id == second,
            "dispatch_not_drained",
        )
        return marker
    finally:
        release.set()
        if queue.tasks:
            await asyncio.gather(*queue.tasks.values(), return_exceptions=True)
        await db.close()


def dispatch_receipts(old, committed):
    rows = committed["strategy_factory_dispatches"]
    require(
        not old["strategy_factory_dispatches"] and len(rows) == 2,
        "unexpected_dispatch_count",
    )
    first, second = rows
    require(
        first["status"] == "success"
        and first["started_at"]
        and first["completed_at"]
        and first["run_id"] == "drain-" + first["dispatch_id"]
        and not first["error"]
        and second["status"] == "failed"
        and second["error"] == "cancelled"
        and not second["started_at"]
        and not second["run_id"]
        and second["completed_at"],
        "unexpected_drain_receipts",
    )
    return dict(
        drained=1,
        cancelled=1,
        admitted_after_stop=len(rows) - 2,
        runner_calls=sum(bool(row["started_at"]) for row in rows),
        completed_id=first["dispatch_id"],
        cancelled_id=second["dispatch_id"],
    )


def lifecycle_receipt(records, kind):
    sid = "control-" + kind
    run_id = "fixture-recovery-" + kind
    events = records["strategy_status_events"]
    require(len(events) == 1, "missing_initial_status")
    (event,) = events
    require(
        len(records["strategies"]) == 1
        and records["strategies"][0]["id"] == sid
        and event["strategy_id"] == sid
        and event["from_status"] is None
        and event["to_status"] == records["strategies"][0]["status"]
        and event["to_status"] in {"diagnostic", "submitted"}
        and event["event_type"] == "status_change"
        and event["actor_id"] == "strategy_factory"
        and event["reason"] == "factory_initial_status"
        and json.loads(event["metadata"]) == {"factory_run_id": run_id}
        and event["created_at"],
        "invalid_initial_status",
    )
    runs = records["strategy_factory_runs"]
    require(
        len(runs) == 1
        and runs[0]["run_id"] == run_id
        and runs[0]["status"] == "success"
        and json.loads(runs[0]["summary"]) == {"mode": "fixture", "input_kind": kind},
        "invalid_initial_status_run",
    )
    return dict(status_events=1, factory_run_id=run_id, strategy_id=sid)


def compare(folder, *, version=4):
    for name in SNAPSHOTS[:3]:
        with _read(folder / name) as conn:
            row = conn.execute(
                "SELECT payload_json FROM strategy_factory_scheduler_state WHERE state_key=?",
                (PAUSE_KEY,),
            ).fetchone()
        if version >= 3 and name == "committed.db":
            require(row is not None, "missing_pause")
            marker = json.loads(row[0])
            require(
                set(marker) == {"reason", "generation"}
                and marker["reason"] == "reconcile"
                and isinstance(marker["generation"], str)
                and len(marker["generation"]) == 32
                and all(c in "0123456789abcdef" for c in marker["generation"]),
                "invalid_pause",
            )
        else:
            require(row is None, "unexpected_pause")
    old, committed, restored = [ledger(folder / name) for name in SNAPSHOTS[:3]]
    require(
        len(old["paper_orders"]) == 1
        and old["paper_orders"][0]["status"] == "pending"
        and not old["paper_trades"],
        "missing_pending_watermark",
    )
    require(
        len(committed["paper_orders"]) == len(committed["paper_trades"]) == 1
        and committed["paper_orders"][0]["status"] == "filled",
        "commit_not_visible",
    )
    order = committed["paper_orders"][0]
    trade = committed["paper_trades"][0]
    require(
        order["id"] == old["paper_orders"][0]["id"]
        and str(order["id"]) == trade["source_order_id"]
        and order["signal_id"] == trade["signal_id"]
        and trade["trade_type"] == "buy",
        "wrong_order_receipt",
    )
    require(old["strategies"] == committed["strategies"], "unexpected_promotion")
    for table, records in committed.items():
        require(records == restored[table], "replay_difference:" + table)
    # Corruption may be present in both copies. Reconcile the committed snapshot
    # against the order, fill, account, daily NAV and position projections.
    evidence = trace(
        folder / "committed.db", trade["strategy_id"], "trade:" + trade["id"]
    )
    require(
        evidence["status"] == "pending" and not evidence["closed_round_trips"],
        "unexpected_round_trip",
    )
    require(
        old["strategy_promotion_reviews"] == committed["strategy_promotion_reviews"]
        and all(not r["promotion_candidate"] for r in committed["paper_accounts"]),
        "unexpected_promotion_review",
    )
    result = dict(old_pending=1, committed_trades=1, ledger_matches=True, promotions=0)
    if version >= 3:
        result["pause_generation"] = marker["generation"]
    if version == 4:
        complete = ledger(folder / "paper.db")
        result["lifecycle"] = lifecycle_receipt(old, folder.name)
        for table in ("strategy_status_events", "strategy_factory_runs"):
            require(old[table] == committed[table] == complete[table], "watermark_difference:" + table)
    if version == 1:
        require(
            not committed["strategy_factory_dispatches"], "unexpected_legacy_dispatch"
        )
    else:
        result.update(
            dispatch=dispatch_receipts(old, committed),
            promotion_reviews_before=len(old["strategy_promotion_reviews"]),
            promotion_reviews_after=len(restored["strategy_promotion_reviews"]),
        )
    return result


async def recover(folder, temp, kind):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.cli.rehearse_factory import prepare

    pending = folder / "pending.db"
    old, new = temp / "old", temp / "new"
    prepare(pending, old, new, provider=SQLiteAdapter)
    working = new / "paper.db"
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import paper_evidence as p; p.asyncio.run(p.settle(p.Path(p.sys.argv[1]), "
            "p.sys.argv[2], terminate=True))",
            str(working),
            kind,
        ],
        cwd=Path(__file__).resolve().parent,
        timeout=45,
        check=False,
    )
    require(child.returncode == 73, "worker_did_not_commit")
    start = time.monotonic()
    marker = await stop_admission(working)
    require(ledger(old / "paper.db") == ledger(pending), "old_read_changed")
    freeze(working, folder / "committed.db")
    target = temp / "recovered.db"
    freeze(folder / "committed.db", target)
    require(ledger(target) == ledger(working), "restore_mismatch")
    point_at(target)
    reopened = SQLiteAdapter(path=target)
    await reopened.initialize()
    try:
        try:
            await reopened.create_strategy_factory_dispatch(
                dict(dispatch_id="forbidden")
            )
        except RuntimeError as exc:
            require(str(exc) == "release_paused", "wrong_pause_error")
        else:
            raise ValueError("restored_queue_open")
        await resume(reopened, marker)
    finally:
        await reopened.close()
    orders, fills = await settle(target, kind, terminate=False)
    require(orders == fills == 0, "duplicate_after_retry")
    freeze(target, folder / "restored.db")
    return dict(
        **compare(folder),
        child_exit=child.returncode,
        admission_closed=True,
        watermark_restored=True,
        replayed_orders=orders,
        replayed_fills=fills,
        recovery_seconds=time.monotonic() - start,
    )


def inspect(folder, kind):
    dbpath = folder / "paper.db"
    sid = "control-" + kind
    with _read(dbpath) as db:
        params = json.loads(
            db.execute("SELECT params FROM strategies WHERE id=?", (sid,)).fetchone()[0]
        )
        schema = db.execute(
            "SELECT type,name,sql FROM sqlite_schema ORDER BY type,name"
        ).fetchall()
    source = (
        "document:doc-control"
        if kind == "event"
        else "factor:" + params["factor_execution"]["factor_key"]
    )
    down = trace(dbpath, sid, source)
    require(
        down["status"] == "reconciled"
        and down["closed_round_trips"] == 1
        and down["paper_only"]
        and down["business_accepted"] == 0,
        "not_reconciled",
    )
    nodes = down["descendants"]
    trades = [node for node in nodes if node.startswith("trade:")]
    for trade in trades:
        require(source in trace(dbpath, sid, trade)["ancestors"], "broken_reverse_link")
    rows = ledger(dbpath)
    sessions = read(folder / "sessions.json")
    require(
        [x[0] for x in sessions] == [f"2026-06-0{i}" for i in range(1, 6)], "bad_dates"
    )
    for i, table in enumerate(("strategy_signals", "paper_orders", "paper_trades"), 1):
        require(
            sum(x[i] for x in sessions) == len(rows[table]) == 2,
            "receipt_difference:" + table,
        )
    require(
        [x[1:4] for x in sessions]
        == [[1, 1, 0], [0, 0, 1], [1, 1, 0], [0, 0, 1], [0, 0, 0]],
        "unexpected_transition",
    )
    observations = sum(node.startswith("forward:") for node in nodes)
    require(len(trades) == 2 and observations == 8, "incomplete_lineage")
    return dict(
        status=down["status"],
        closed_round_trips=down["closed_round_trips"],
        signals=len(rows["strategy_signals"]),
        orders=len(rows["paper_orders"]),
        trades=len(trades),
        reverse_traces=len(trades),
        forward_observations=observations,
        sessions=len(sessions),
        schema_sha256=hashlib.sha256(json.dumps(schema).encode()).hexdigest(),
        version=down["version"],
        execution_contract_hash=down["execution_contract_hash"],
    ), down


def verify(directory):
    manifest = read(directory / "manifest.json")
    require(
        manifest["mode"] == "fixture"
        and manifest["business_accepted"] == 0
        and set(manifest["chains"]) == set(KINDS),
        "invalid_scope",
    )
    for kind in KINDS:
        folder = directory / kind
        require(
            not folder.is_symlink()
            and {f.name for f in folder.iterdir()} == set(FILES),
            "unexpected_bundle_contents",
        )
        expected = manifest["chains"][kind]
        hashes = {name: checksum(folder / name) for name in FILES}
        require(hashes == expected["files"], "artifact_changed")
        actual, lineage = inspect(folder, kind)
        require(dict(**actual, files=hashes) == expected, "summary_changed")
        if manifest.get("lineage_version", 1) == 1:
            # Earlier bundles had no fill nodes. The trace above still checks
            # every archived receipt against the raw trade before projection.
            lineage["descendants"] = [
                node for node in lineage["descendants"] if not node.startswith("fill:")
            ]
            lineage["edges"] = [
                pair
                for pair in lineage["edges"]
                if not any(node.startswith("fill:") for node in pair)
            ]
        else:
            require(manifest["lineage_version"] == 2, "unknown_lineage_version")
        require(
            json.loads(json.dumps(lineage)) == read(folder / "lineage.json"),
            "lineage_changed",
        )
        recovery = read(folder / "recovery.json")
        version = manifest.get("recovery_version", 1)
        require(type(version) is int and version in (1, 2, 3, 4), "unknown_recovery_version")
        require(
            ("pause_generation" in recovery) == (version >= 3), "wrong_pause_version"
        )
        require(("lifecycle" in recovery) == (version == 4), "wrong_lifecycle_version")
        duration = recovery.get("recovery_seconds")
        require(
            type(duration) in (int, float) and 0 <= duration < float("inf"),
            "invalid_recovery_duration",
        )
        for name, value in dict(
            **compare(folder, version=version),
            child_exit=73,
            admission_closed=True,
            watermark_restored=True,
            replayed_orders=0,
            replayed_fills=0,
        ).items():
            require(
                type(recovery[name]) is type(value) and recovery[name] == value,
                "wrong_recovery:" + name,
            )


async def build(directory):
    require(__debug__, "run_without_optimization")
    directory.mkdir(mode=0o700)
    from strategy_factory.api.runtime import register_factory_schema
    from test_factory_paper_roundtrip import run_chain

    register_factory_schema()
    manifest = dict(
        mode="fixture",
        business_accepted=0,
        phase="P8",
        recovery_version=4,
        lineage_version=2,
        chains={},
        python=sys.version.split()[0],
        sqlite=sqlite3.sqlite_version,
        start=datetime.now(timezone.utc).isoformat(),
        command="python -B packages/akshare-mcp/tests/paper_evidence.py build <new-directory>",
    )
    for kind in KINDS:
        folder = directory / kind
        folder.mkdir(mode=0o700)
        with TemporaryDirectory(dir=directory) as work:
            temp = Path(work)
            db = temp / "chain.db"
            point_at(db)
            result = await run_chain(
                db, kind, fault=True, pending_snapshot=temp / "pending.db",
                run_id="fixture-recovery-" + kind,
            )
            require(
                result["mode"] == "fixture" and result["business_accepted"] == 0,
                "invalid_fixture",
            )
            freeze(db, folder / "paper.db")
            freeze(temp / "pending.db", folder / "pending.db")
            write(folder / "sessions.json", result["daily"])
            write(folder / "recovery.json", await recover(folder, temp, kind))
        summary, lineage = inspect(folder, kind)
        write(folder / "lineage.json", lineage)
        summary["files"] = {name: checksum(folder / name) for name in FILES}
        manifest["chains"][kind] = summary
    manifest["end"] = datetime.now(timezone.utc).isoformat()
    write(directory / "manifest.json", manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["build", "verify"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    directory = args.directory.resolve()
    if args.action == "build":
        asyncio.run(build(directory))
    verify(directory)
    print("P8 fixture verified: event + factor, two closed trips, business_accepted=0")
