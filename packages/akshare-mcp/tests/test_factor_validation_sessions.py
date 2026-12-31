"""A factor's training labels use exchange sessions and exact closing prices."""
from datetime import date, timedelta

import pytest

from aiask_quant_core.storage.sqlite import SQLiteAdapter
from akshare_mcp.services.factor_validation_pipeline import validate_factor_candidate_pipeline


CODES = ["000001", "000002", "000003", "000004", "000005"]
CANDIDATE = {
    "name": "session_alignment", "hypothesis": "fixed holding period", "family": "momentum",
    "inputs": ["close"], "expression_dsl": "close",
}


def _days():
    # Independent fixture from the 2025 exchange calendar. The National Day
    # closure must not consume any of the requested holding sessions.
    first = date(2025, 7, 2)
    closed = {date(2025, 10, day) for day in range(1, 9)}
    return [(first + timedelta(days=i)).isoformat() for i in range(132)
            if (first + timedelta(days=i)).weekday() < 5 and first + timedelta(days=i) not in closed]


@pytest.mark.asyncio
async def test_missing_market_session_and_suspended_stock_keep_exact_label_end(tmp_path):
    path = tmp_path / "sessions.sqlite3"
    db = SQLiteAdapter(path=path)
    await db.initialize()
    days = _days()
    missing_market = days[-3]
    suspended = days[-2]
    latest_measurable_start = days[-4]
    async def validate():
        return await validate_factor_candidate_pipeline(
            db, CANDIDATE, codes=CODES, horizon_days=2, max_dates=40,
            min_cross_section=3, persist_outputs=True, bind_evidence_identity=True,
        )
    try:
        for j, code in enumerate(CODES, 1):
            rows = []
            for i, day in enumerate(days):
                if day == missing_market or (day == suspended and code == CODES[0]):
                    continue
                price = 20 + j + j * i / 100
                rows.append(dict(date=day, open=price, high=price, low=price, close=price, volume=10000, amount=price * 10000))
            await db.save_klines(code, rows)
        result = await validate()
        rows = {row["date"]: row for row in result["cross_section_dates"]}
        assert days[-5] not in rows  # the end of this window is missing for every stock
        assert days[-3] not in rows  # the start of this window is missing for every stock
        assert rows[latest_measurable_start]["sample_size"] == 4
        assert rows[latest_measurable_start]["end"] == suspended
        assert rows["2025-09-30"]["end"] == "2025-10-10"
        for row in result["latest_snapshot"]["top_codes"]:
            assert row["end"] == suspended
            j = CODES.index(row["code"]) + 1
            start_price = 20 + j + j * days.index(latest_measurable_start) / 100
            end_price = 20 + j + j * days.index(suspended) / 100
            assert row["future_return"] == pytest.approx(end_price / start_price - 1)
        scope = result["coverage"]["diagnostic_counts"]
        assert scope["missing_signal_close"] >= len(CODES)
        assert scope["missing_label_close"] >= len(CODES) + 1
        assert result["lookahead_audit"]["tail_check"]["passed"]
        key = result["persisted_outputs"]["factor_key"]
        assert key.startswith("factor_evidence:v2:")
    finally:
        await db.close()
    reread = SQLiteAdapter(path=path)
    await reread.initialize()
    try:
        async with reread.acquire() as conn:
            stored = await conn.fetch("SELECT ic_date, stock_count FROM factor_ic_history WHERE factor_name=$1 AND period='2'", key)
        assert {row["ic_date"]: row["stock_count"] for row in stored} == {
            day: result["sample_size"] for day, result in rows.items()
        }
    finally:
        await reread.close()
