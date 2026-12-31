"""Offline P9 load probe. Run with the checkout's factory Python from the root."""

import asyncio
from contextlib import closing
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import resource
import sqlite3
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for package in ("strategy-factory", "aiask-quant-core", "akshare-mcp"):
    sys.path.insert(0, str(ROOT / "packages" / package / "src"))
from aiask_quant_core.testing import hermetic  # noqa: E402

hermetic.install()
from strategy_factory.application import oos_freeze as freeze, oos_maturity as maturity  # noqa: E402
from strategy_factory.application.candidate_archive import write_candidate_archive  # noqa: E402


def check(condition, detail):
    if not condition:
        raise RuntimeError(detail)


async def probe(work):
    database = work / "probe.db"
    reports = []
    cutoff = date(2026, 1, 5)
    seen = set()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "CREATE TABLE kline_1d (time TEXT,code TEXT,open REAL,high REAL,low REAL,close REAL,volume INTEGER, PRIMARY KEY(code,time))"
        )
    for batch in range(3):
        started = time.monotonic()
        cpu = time.process_time()
        frozen = cutoff.isoformat() + "T09:00:00Z"
        sessions = freeze.plan_future_window(frozen)["planned_sessions"]
        check(
            len(sessions) == 20 and sessions[0] > cutoff.isoformat(), "window overlap"
        )
        candidates = [
            dict(
                candidate_id=f"probe-{batch}-{i}",
                strategy_type="buy_and_hold",
                params={},
                target_symbols=[f"{i:06d}"],
                execution_assumptions=dict(
                    commission_rate=0.001,
                    slippage_bps=5,
                    execution_price_policy="next_open",
                ),
            )
            for i in range(1, 101)
        ]
        ref = write_candidate_archive(
            f"probe-{batch}", "evaluated", dict(candidates=candidates)
        )
        with patch.object(freeze, "database_utc_now", return_value=frozen):

            def register():
                return freeze.freeze_candidates_from_archive(
                    database, ref, selection_data_end=cutoff.isoformat()
                )

            first = register()
            repeat = register()
        ids = [row["seal_id"] for row in first["seals"]]
        check(
            first["created_count"] == repeat["existing_count"] == len(set(ids)) == 100
            and repeat["created_count"] == 0
            and ids == [row["seal_id"] for row in repeat["seals"]]
            and seen.isdisjoint(ids),
            "seal mismatch",
        )
        seen.update(ids)
        warmup = []
        cursor = cutoff
        while len(warmup) < 80:
            if cursor.weekday() < 5:
                warmup.append(cursor.isoformat())
            cursor -= timedelta(days=1)
        with closing(sqlite3.connect(database)) as db, db:
            db.executemany(
                "INSERT OR IGNORE INTO kline_1d VALUES (?,?,?,?,?,?,?)",
                (
                    (
                        day,
                        f"{i:06d}",
                        price,
                        price + 0.01,
                        price - 0.01,
                        price,
                        10000000,
                    )
                    for day in sorted(warmup) + sessions
                    for i in range(1, 101)
                    for price in [
                        10
                        + i * 0.01
                        + (date.fromisoformat(day) - date(2026, 1, 1)).days * 0.01
                    ]
                ),
            )

        def digest():
            return hashlib.sha256(database.read_bytes()).hexdigest()

        before = digest()
        cutoff = date.fromisoformat(sessions[-1])
        with patch.object(
            maturity, "database_utc_now", return_value=cutoff.isoformat() + "T09:00:00Z"
        ):
            pending = await maturity.evaluate_sealed_holdout(
                database, ids[0], work, replay=True
            )
            check(
                pending["status"] == "sealed_pending"
                and pending["total_return"] is None,
                "premature replay",
            )
        durations = []
        with patch.object(
            maturity,
            "database_utc_now",
            return_value=(cutoff + timedelta(days=1)).isoformat() + "T09:00:00Z",
        ):
            for key in ids:
                tick = time.monotonic()
                result = await maturity.evaluate_sealed_holdout(
                    database, key, work, replay=True
                )
                durations.append(time.monotonic() - tick)
                check(
                    result["status"] == "measured"
                    and result["quality_admission_granted"] is False
                    and result["database_writes"] is False
                    and result["seal_id"] == key,
                    result.get("reason"),
                )
        check(digest() == before, "database changed")
        reports.append(
            dict(
                start=sessions[0],
                end=sessions[-1],
                registered=len(ids),
                duplicates=repeat["existing_count"],
                early_waits=1,
                measured=len(durations),
                remaining=len(ids) - len(durations),
                queue_peak=len(ids),
                cpu_seconds=time.process_time() - cpu,
                p50_seconds=sorted(durations)[49],
                p95_seconds=sorted(durations)[94],
                p99_seconds=sorted(durations)[98],
                latency_seconds=durations,
                elapsed_seconds=time.monotonic() - started,
                read_only=True,
            )
        )
    return dict(
        python=sys.version.split()[0],
        mode="synthetic",
        slo_status="pending_approval",
        sqlite_lock_wait_seconds=None,
        provider_retries=None,
        business_accepted=0,
        windows=reports,
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        * (1 if sys.platform == "darwin" else 1024),
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=ROOT / ".aiask-local" / "tmp") as temp:
        work = Path(temp)
        os.environ["AIASK_FACTORY_CANDIDATE_ARCHIVE_DIR"] = str(work / "archive")
        report = asyncio.run(asyncio.wait_for(probe(work), timeout=180))
        print(json.dumps(report, indent=2))
