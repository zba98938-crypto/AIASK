"""P8 / S10-06. A separate reader must detect stale or changed paper evidence."""

import json
from pathlib import Path
import subprocess
import sys
import sqlite3
import hashlib
from contextlib import closing


def run(action, directory):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            str(Path(__file__).with_name("paper_evidence.py")),
            action,
            str(directory),
        ],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )


def test_reopen_both_chains_after_unacknowledged_commit_and_detect_damage(tmp_path):
    folder = tmp_path / "evidence"
    built = run("build", folder)
    assert built.returncode == 0, built.stderr[-1000:]
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["mode"] == "fixture" and manifest["business_accepted"] == 0
    assert set(manifest["chains"]) == {"event", "factor"}
    for kind, chain in manifest["chains"].items():
        assert chain["closed_round_trips"] == 1
        assert chain["forward_observations"] == 8
        assert chain["signals"] == chain["orders"] == chain["trades"] == 2
        assert chain["sessions"] == 5
        assert chain["status"] == "reconciled"
        assert chain["reverse_traces"] == 2
        drill = json.loads((folder / kind / "recovery.json").read_text())
        assert drill["old_pending"] == 1 and drill["committed_trades"] == 1
        assert drill["child_exit"] == 73 and drill["admission_closed"]
        assert drill["replayed_fills"] == drill["replayed_orders"] == 0
        assert drill["watermark_restored"] and drill["ledger_matches"]
        assert (
            manifest["recovery_version"] == 4 and len(drill["pause_generation"]) == 32
        )
        assert drill["lifecycle"] == {
            "status_events": 1,
            "factory_run_id": "fixture-recovery-" + kind,
            "strategy_id": "control-" + kind,
        }
        assert drill["promotions"] == 0
        assert drill["dispatch"]["drained"] == 1
        assert drill["dispatch"]["cancelled"] == 1
        assert drill["dispatch"]["admitted_after_stop"] == 0
        assert drill["dispatch"]["runner_calls"] == 1
        assert drill["promotion_reviews_before"] == drill["promotion_reviews_after"]
        assert drill["recovery_seconds"] >= 0
    first = (folder / "manifest.json").read_bytes()
    assert run("build", folder).returncode != 0  # never overwrite the initial evidence
    checked = run("verify", folder)
    assert checked.returncode == 0, checked.stderr[-1000:]
    assert (folder / "manifest.json").read_bytes() == first
    for version in (2, 3, True, 4.0):
        downgraded = dict(json.loads(first), recovery_version=version)
        (folder / "manifest.json").write_text(json.dumps(downgraded))
        assert run("verify", folder).returncode != 0
    (folder / "manifest.json").write_bytes(first)
    committed = folder / "event" / "committed.db"
    pristine = committed.read_bytes()
    with closing(sqlite3.connect(committed)) as db, db:
        assert (
            db.execute(
                "DELETE FROM strategy_factory_scheduler_state WHERE payload_json LIKE '%reconcile%'"
            ).rowcount
            == 1
        )
    altered = json.loads(first)
    altered["chains"]["event"]["files"]["committed.db"] = hashlib.sha256(
        committed.read_bytes()
    ).hexdigest()
    (folder / "manifest.json").write_text(json.dumps(altered))
    assert "missing_pause" in run("verify", folder).stderr
    committed.write_bytes(pristine)
    (folder / "manifest.json").write_bytes(first)
    receipts = folder / "event" / "sessions.json"
    original = receipts.read_bytes()
    receipts.write_text("[]")
    assert run("verify", folder).returncode != 0
    receipts.write_bytes(original)
    manifest["chains"]["factor"]["trades"] = 3
    (folder / "manifest.json").write_text(json.dumps(manifest))
    assert run("verify", folder).returncode != 0
    (folder / "manifest.json").write_bytes(first)
    # A rehashed archive must not hide an extra dispatch or promotion.
    restored = folder / "event" / "restored.db"
    before = restored.read_bytes()
    for sql in (
        "UPDATE strategy_factory_dispatches SET status='queued' WHERE status='failed'",
        "UPDATE paper_accounts SET promotion_candidate=1",
        "DELETE FROM strategy_trade_position_fills",
        "DELETE FROM strategy_status_events",
        "UPDATE strategy_factory_runs SET status='failed'",
    ):
        with closing(sqlite3.connect(restored)) as db, db:
            assert db.execute(sql).rowcount == 1
        altered = json.loads(first)
        altered["chains"]["event"]["files"]["restored.db"] = hashlib.sha256(
            restored.read_bytes()
        ).hexdigest()
        (folder / "manifest.json").write_text(json.dumps(altered))
        failed = run("verify", folder)
        assert failed.returncode != 0 and "replay_difference" in failed.stderr
        restored.write_bytes(before)
    (folder / "manifest.json").write_bytes(first)
    # Equal copies cannot hide a shared omission of the initial audit event.
    altered = json.loads(first)
    for name in ("pending.db", "committed.db", "restored.db"):
        path = folder / "event" / name
        with closing(sqlite3.connect(path)) as db, db:
            assert db.execute("DELETE FROM strategy_status_events").rowcount == 1
        altered["chains"]["event"]["files"][name] = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
    (folder / "manifest.json").write_text(json.dumps(altered))
    assert "missing_initial_status" in run("verify", folder).stderr
    (folder / "manifest.json").write_bytes(first)
    with (folder / "factor" / "paper.db").open("ab") as out:
        out.write(b"wrong-version")
    assert "artifact_changed" in run("verify", folder).stderr


def test_reader_rejects_shared_omission(tmp_path):
    import asyncio
    import importlib.util
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    import pytest

    spec = importlib.util.spec_from_file_location(
        "reader_check", Path(__file__).with_name("paper_reader_compat.py")
    )
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    folder = tmp_path / "bundle"
    built = run("build", folder)
    assert built.returncode == 0, built.stderr[-500:]
    path = folder / "event" / "paper.db"
    before = reader.checksum(path)
    assert asyncio.run(reader.read(path, SQLiteAdapter))["paper_trades"]["count"] == 2

    class IncompleteReader:
        def __init__(self, **options):
            self.adapter = SQLiteAdapter(**options)

        def __getattr__(self, key):
            return getattr(self.adapter, key)

        async def list_strategy_paper_trades(self, *args, **kwargs):
            return (await self.adapter.list_strategy_paper_trades(*args, **kwargs))[:-1]

    with pytest.raises(ValueError, match="incomplete_read:paper_trades"):
        asyncio.run(reader.read(path, IncompleteReader))
    assert reader.checksum(path) == before


def test_replay_verifies_native_receipts(tmp_path):
    import sqlite3
    from contextlib import closing
    import pytest
    from strategy_factory.cli.compare_replay import paper_fills

    folder = tmp_path / "bundle"
    built = run("build", folder)
    assert built.returncode == 0, built.stderr[-500:]
    for chain in ("event", "factor"):
        path = folder / chain / "paper.db"
        with closing(sqlite3.connect(path)) as db:
            days = sorted(
                {
                    r[0]
                    for r in db.execute(
                        "SELECT substr(trade_time,1,10) FROM paper_trades"
                    )
                }
            )
            assert len(days) == 2
            assert len(paper_fills(path, set(days))) == 2
            assert len(paper_fills(path, {days[0]})) == 1
            db.execute(
                "CREATE TEMP TABLE originals AS SELECT * FROM strategy_trade_position_fills"
            )
            for fault, error in [
                ("DELETE FROM strategy_trade_position_fills", "audit_fill_coverage"),
                (
                    "UPDATE strategy_trade_position_fills SET amount=amount+1",
                    "audit_fill_binding",
                ),
                (
                    "UPDATE strategy_trade_position_fills SET trade_id='unlinked' WHERE rowid=(SELECT min(rowid) FROM strategy_trade_position_fills)",
                    "audit_fill_coverage",
                ),
            ]:
                with db:
                    db.execute(fault)
                with pytest.raises(ValueError, match=error):
                    paper_fills(path, set(days))
                with db:
                    db.execute("DELETE FROM strategy_trade_position_fills")
                    db.execute(
                        "INSERT INTO strategy_trade_position_fills SELECT * FROM originals"
                    )
            with db:
                db.execute(
                    "CREATE TEMP TABLE original_trades AS SELECT * FROM paper_trades"
                )
            for mutation in ("amount=amount+1", "commission=-1", "price=0,amount=0"):
                with db:
                    for table in ("paper_trades", "strategy_trade_position_fills"):
                        db.execute(f"UPDATE {table} SET {mutation}")
                with pytest.raises(ValueError, match="audit_fill_economics"):
                    paper_fills(path, set(days))
                with db:
                    db.execute("DELETE FROM strategy_trade_position_fills")
                    db.execute("DELETE FROM paper_trades")
                    db.execute("INSERT INTO paper_trades SELECT * FROM original_trades")
                    db.execute(
                        "INSERT INTO strategy_trade_position_fills SELECT * FROM originals"
                    )
            with db:
                db.execute("DELETE FROM paper_trades")
            with pytest.raises(ValueError, match="audit_fill_coverage"):
                paper_fills(path, set(days))
