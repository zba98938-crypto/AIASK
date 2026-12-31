import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "day,observed,reason",
    [
        ("2026-10-08", True, None),
        ("2026-10-10", True, "calendar_disagreement"),
        ("2026-10-08", False, "no_market_evidence"),
        ("2026-10-10", False, "no_market_evidence"),
        ("2026-10-08", None, "market_database_unavailable"),
    ],
)
def test_snapshot_gate(tmp_path, day, observed, reason):
    path = tmp_path / "snapshot #1.sqlite"
    if observed is not None:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE kline_1d(time TEXT, code TEXT)")
            db.execute("CREATE TABLE margin_market_flow(trade_date TEXT)")
            if observed:
                db.execute("INSERT INTO margin_market_flow VALUES (?)", (day,))
    before = path.read_bytes() if path.exists() else None
    script = (
        Path(__file__).resolve().parents[3]
        / "scripts/diagnostics/check_trading_calendar_agreement.py"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(script),
            "--db",
            str(path),
            "--from",
            day,
            "--to",
            day,
            "--json",
            "--strict",
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == (0 if reason is None else 1)
    report = json.loads(result.stdout)
    assert report["agree"] is (reason is None)
    assert report["reason"] == reason
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.parametrize(
    "start,end,bad_day,reason",
    [
        ("2026-10-09", "2026-10-08", None, "invalid_date_window"),
        ("2026-02-30", "2026-10-08", None, "invalid_date_window"),
        ("2026-02-01", "2026-03-01", "2026-02-30", "invalid_market_date"),
        ("2026-02-01", "2026-03-01", "2026-02-05junk", "invalid_market_date"),
    ],
)
def test_invalid_calendar_inputs(tmp_path, start, end, bad_day, reason):
    path = tmp_path / "calendar.sqlite"
    if bad_day:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE kline_1d(time TEXT, code TEXT)")
            db.execute("CREATE TABLE margin_market_flow(trade_date TEXT)")
            db.execute("INSERT INTO margin_market_flow VALUES (?)", (bad_day,))
    before = path.read_bytes() if path.exists() else None
    script = (
        Path(__file__).resolve().parents[3]
        / "scripts/diagnostics/check_trading_calendar_agreement.py"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(script),
            "--db",
            str(path),
            "--from",
            start,
            "--to",
            end,
            "--json",
            "--strict",
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert json.loads(result.stdout) == {
        "agree": False,
        "reason": reason,
        "window": [start, end],
    }
    assert (path.read_bytes() if path.exists() else None) == before
