"""Audited incremental bar ingestion that never rewrites an existing date."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from aiask_quant_core.runtime_paths import project_database_path, project_path

MARKET_TZ = ZoneInfo("Asia/Shanghai")


def write_evidence(directory: Path, document: Any) -> dict[str, Any]:
    encoded = json.dumps(document, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    directory = project_path(directory, name="FREE_DATA_DAILY_AUDIT_DIR")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{digest}.json.gz"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            with gzip.GzipFile(filename="", fileobj=handle, mode="wb", mtime=0) as compressed:
                compressed.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return {"path": str(path.resolve()), "sha256": digest}


def closed_date(now: datetime | None = None) -> date:
    now = (now or datetime.now(MARKET_TZ)).astimezone(MARKET_TZ)
    # Leave the close feed time to settle before ingesting today's daily bar.
    return now.date() if now.time() >= time(16) else now.date() - timedelta(days=1)


def read_history(database: Path, code: str) -> list[dict[str, Any]]:
    connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(
            "SELECT * FROM kline_1d WHERE code=? ORDER BY time DESC LIMIT 300", (code,)
        )]
    finally:
        connection.close()


def _number(value: Any, *, required: bool = False) -> float | None:
    if value is None:
        if required:
            raise ValueError("required_provider_number_missing")
        return None
    if isinstance(value, bool):
        raise ValueError("invalid_provider_number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError("invalid_provider_number")
    return number


def _provider_rows(code: str, fetched: dict, cutoff: date) -> dict[str, dict]:
    if fetched.get("all_channels_failed") or not fetched.get("rows"):
        raise ValueError("all_channels_failed")
    channel = fetched.get("channel")
    if channel not in {"sina", "eastmoney", "tencent"}:
        raise ValueError("unknown_bar_provider")
    rows: dict[str, dict] = {}
    for raw in fetched["rows"]:
        day = date.fromisoformat(str(raw.get("date")))
        if str(raw.get("date")) != day.isoformat() or raw.get("code") != code:
            raise ValueError("bar_identity_invalid")
        if day > cutoff:
            continue
        if day.weekday() >= 5:
            raise ValueError("nontrading_bar_date")
        values = {key: _number(raw.get(key), required=True) for key in ("open", "high", "low", "close", "volume")}
        if min(values[key] for key in ("open", "high", "low", "close")) <= 0:
            raise ValueError("nonpositive_price")
        if values["high"] < max(values["open"], values["close"], values["low"]) or values["low"] > min(values["open"], values["close"]):
            raise ValueError("invalid_ohlc")
        if values["volume"] != int(values["volume"]):
            raise ValueError("fractional_share_volume")
        # Only Eastmoney f57 is an actual turnover observation in these feeds.
        values["amount"] = _number(raw.get("amount")) if channel == "eastmoney" else None
        values["turnover"] = _number(raw.get("turnover"))
        row = {"date": day.isoformat(), "code": code, **values}
        if row["date"] in rows and rows[row["date"]] != row:
            raise ValueError("conflicting_duplicate_provider_date")
        rows[row["date"]] = row
    return rows


def _stored_rows(code: str, history: list[dict]) -> dict[str, dict]:
    stored: dict[str, dict] = {}
    for row in history:
        day = str(row["time"])[:10]
        if day in stored:
            # Date-only and timestamp keys can coexist in legacy storage.
            # Selecting either would hide the other raw observation.
            raise ValueError(f"duplicate_stored_trade_date:{code}:{day}")
        stored[day] = row
    if not stored:
        raise ValueError("stored_series_identity_unavailable")
    return stored


def _check_overlap(stored: dict, rows: dict) -> list[str]:
    overlaps = sorted(set(rows) & set(stored))
    if len(overlaps) < 5:
        raise ValueError("insufficient_settled_overlap")
    for day in overlaps:
        old, new = stored[day], rows[day]
        for key in ("open", "high", "low", "close", "volume"):
            a, b = _number(old.get(key), required=True), new[key]
            tolerance = 0.01 if key == "volume" else 1e-4
            if abs(a - b) > tolerance * max(abs(a), 1e-12):
                raise ValueError(f"stored_history_mismatch:{key}:{day}")
    return overlaps


def prepare_append(code: str, fetched: dict, history: list[dict], *, cutoff: date) -> dict:
    """Verify source identity/units before planning strictly new closed bars."""
    stored = _stored_rows(code, history)
    rows = _provider_rows(code, fetched, cutoff)
    overlaps = _check_overlap(stored, rows)
    last_day = max(stored)
    channel = fetched["channel"]
    from strategy_factory.api.trading_calendar import get_trading_calendar

    calendar = get_trading_calendar()
    new_rows = [rows[day] for day in sorted(rows) if day > last_day]
    if any(not calendar.is_trading_day(date.fromisoformat(row["date"])) for row in new_rows):
        raise ValueError("nontrading_bar_date")
    previous = float(stored[last_day]["close"])
    for row in new_rows:
        row["change_pct"] = (row["close"] / previous - 1) * 100
        previous = row["close"]
    return {
        "code": code, "channel": channel, "stored_last_date": last_day,
        "overlap_count": len(overlaps), "new_rows": new_rows,
        "historical_rows_untouched": True,
        "amount_basis": "provider_f57" if channel == "eastmoney" else "unavailable",
        "amount_unavailable_reason": "source_does_not_publish_amount" if channel != "eastmoney" else None,
    }


def append_daily_rows(database: Path, code: str, fetched: dict, *, audit_dir: Path, cutoff: date | None = None) -> dict:
    database = project_database_path(database)
    audit_dir = project_path(audit_dir, name="FREE_DATA_DAILY_AUDIT_DIR")
    # Check all destinations before writing the database. A path error must
    # not be mislabeled as a serialization failure in the provider's data.
    for section in ("inputs", "invalid_inputs", "plans", "receipts"):
        project_path(audit_dir / section, name="FREE_DATA_DAILY_AUDIT_DIR")
    history = read_history(database, code)
    # Rejected histories are evidence too; persist them before validation.
    try:
        inputs = write_evidence(audit_dir / "inputs", {
            "observed_at": datetime.now(MARKET_TZ).isoformat(),
            "code": code, "fetched": fetched, "stored_history": history,
        })
    except ValueError as exc:
        write_evidence(audit_dir / "invalid_inputs", {
            "code": code, "input_repr": repr(fetched), "stored_history_repr": repr(history),
            "reason": "invalid_provider_number", "serialization_error": str(exc),
        })
        raise ValueError("invalid_provider_number") from exc
    plan = prepare_append(code, fetched, history, cutoff=cutoff or closed_date())
    # Persist inputs and the complete write intent before opening a writer.
    evidence = write_evidence(audit_dir / "plans", {
        "observed_at": datetime.now(MARKET_TZ).isoformat(),
        "plan": plan, "fetched": fetched, "stored_history": history, "inputs": inputs,
    })
    connection = sqlite3.connect(database.resolve().as_uri() + "?mode=rw", uri=True, timeout=30)
    inserted = 0
    try:
        connection.execute("BEGIN IMMEDIATE")
        latest = connection.execute("SELECT MAX(substr(time,1,10)) FROM kline_1d WHERE code=?", (code,)).fetchone()[0]
        if latest != plan["stored_last_date"]:
            raise ValueError("stored_series_changed_during_fetch")
        for row in plan["new_rows"]:
            cursor = connection.execute(
                "INSERT INTO kline_1d(time,code,open,high,low,close,volume,amount,turnover,change_pct) "
                "SELECT ?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS "
                "(SELECT 1 FROM kline_1d WHERE code=? AND substr(time,1,10)=?)",
                (row["date"] + "T15:00:00+08:00", code, *(row[key] for key in ("open", "high", "low", "close", "volume", "amount", "turnover", "change_pct")), code, row["date"]),
            )
            inserted += cursor.rowcount
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()
    result = {key: value for key, value in plan.items() if key != "new_rows"}
    result.update(accepted_count=inserted, rejected_count=0, planned_count=len(plan["new_rows"]), evidence=evidence)
    result["missing_amount_count"] = sum(row["amount"] is None for row in plan["new_rows"])
    result["receipt"] = write_evidence(audit_dir / "receipts", result)
    return result


def _read_all_rows(connection: sqlite3.Connection, code: str) -> list[dict]:
    connection.row_factory = sqlite3.Row
    return [dict(row) for row in connection.execute(
        'SELECT * FROM kline_1d WHERE code=? ORDER BY time', (code,)
    )]


def backfill_daily_rows(
    database: Path, code: str, feeds: list[dict], *, audit_dir: Path,
    cutoff: date | None = None, apply: bool = False,
) -> dict:
    """Extend a settled series backwards using the shared span of two providers."""
    from contextlib import closing
    from strategy_factory.api.trading_calendar import get_trading_calendar

    database = project_database_path(database)
    audit_dir = project_path(audit_dir, name='FREE_DATA_DAILY_AUDIT_DIR')
    for section in ('inputs', 'plans', 'receipts'):
        project_path(audit_dir / section, name='FREE_DATA_DAILY_AUDIT_DIR')
    cutoff = cutoff or closed_date()
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=30)) as conn:
        history = _read_all_rows(conn, code)
    inputs = write_evidence(audit_dir / 'inputs', {
        'observed_at': datetime.now(MARKET_TZ).isoformat(), 'cutoff': cutoff.isoformat(),
        'code': code, 'feeds': feeds, 'stored_history': history,
    })
    channels = [feed.get('channel') for feed in feeds]
    if len(channels) != 2 or len(set(channels)) != 2:
        raise ValueError('backfill_two_distinct_sources_required')
    stored = _stored_rows(code, history)
    settled = {day: row for day, row in stored.items() if day <= cutoff.isoformat()}
    primary, secondary = [_provider_rows(code, feed, cutoff) for feed in feeds]
    overlaps = [_check_overlap(settled, feed) for feed in (primary, secondary)]
    first = min(stored)
    # The feeds can have different lookback lengths. Require the same coverage
    # throughout their shared span, including at the boundary with stored data.
    start = max(min(primary), min(secondary))
    days = [sorted(day for day in feed if start <= day < first) for feed in (primary, secondary)]
    if days[0] != days[1]:
        raise ValueError('backfill_inconsistent_historical_dates')
    # A single provider offering an older tail is useful diagnostics, but there
    # is no verified history to add when their shared span starts at the seam.
    if not days[0] and any(day < first for day in set(primary) | set(secondary)):
        raise ValueError('backfill_no_corroborated_history')
    rows = []
    previous = None
    calendar = get_trading_calendar()
    for day in days[0]:
        a, b = primary[day], secondary[day]
        for key in ('open', 'high', 'low', 'close', 'volume'):
            tolerance = 0.01 if key == 'volume' else 1e-4
            if abs(a[key] - b[key]) > tolerance * max(abs(a[key]), 1e-12):
                raise ValueError(f'backfill_provider_mismatch:{key}:{day}')
        if not calendar.is_trading_day(date.fromisoformat(day)):
            raise ValueError(f'backfill_nontrading_bar_date:{day}')
        amount = a['amount'] if channels[0] == 'eastmoney' else b['amount']
        rows.append(dict(a, amount=amount, change_pct=(a['close'] / previous - 1) * 100 if previous else None))
        previous = a['close']
    plan = write_evidence(audit_dir / 'plans', {
        'inputs': inputs, 'code': code, 'channels': channels, 'stored_first_date': first,
        'overlap_counts': list(map(len, overlaps)), 'new_rows': rows, 'apply': apply,
    })
    if apply and rows:
        columns = ('open', 'high', 'low', 'close', 'volume', 'amount', 'turnover', 'change_pct')
        with closing(sqlite3.connect(database.as_uri() + '?mode=rw', uri=True, timeout=30)) as conn:
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                if _read_all_rows(conn, code) != history:
                    raise ValueError('stored_series_changed_during_fetch')
                conn.executemany(
                    'INSERT INTO kline_1d(time,code,open,high,low,close,volume,amount,turnover,change_pct) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?)',
                    [(row['date'] + 'T15:00:00+08:00', code, *(row[key] for key in columns)) for row in rows],
                )
                readback = _read_all_rows(conn, code)
                if (readback[len(rows):] != history or len(readback) != len(rows) + len(history)
                        or any(old['time'] != row['date'] + 'T15:00:00+08:00'
                               or any(old[key] != row[key] for key in columns)
                               for old, row in zip(readback, rows))):
                    raise ValueError('backfill_readback_mismatch')
    result = {
        'planned_count': len(rows), 'accepted_count': len(rows) if apply else 0,
        'missing_amount_count': sum(row['amount'] is None for row in rows),
        'stored_first_date': first, 'planned_first_date': rows[0]['date'] if rows else None,
        'channels': channels, 'applied': apply, 'evidence': plan,
    }
    if apply:
        result['receipt'] = write_evidence(audit_dir / 'receipts', result)
    return result
