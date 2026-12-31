"""Financial and valuation input cutoffs for daily factors."""

import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta

import pytest

from akshare_mcp.services.factors.batch import BatchFactorRequest, compute_batch_factors
from akshare_mcp.services.factors.measurements import _load_valuation_snapshot


def test_missing_historical_valuation_does_not_use_current_stock_info():
    class Db:
        async def get_stock_info(self, _code):
            return {"pe_ratio": 8, "pb_ratio": 2, "market_cap": 9e9}

    db = Db()
    assert asyncio.run(_load_valuation_snapshot(db, "600001", as_of_date=date(2026, 10, 1))) == {}
    assert asyncio.run(_load_valuation_snapshot(db, "600001"))["pe_ratio"] == 8


def test_valuation_requires_same_session_and_observation_before_close(tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    async def exercise():
        db = SQLiteAdapter(tmp_path / "quotes.sqlite3")
        await db.initialize()
        try:
            async with db.acquire() as conn:
                await conn.executemany(
                    "INSERT INTO stock_quotes(code,time,pe,pb,updated_at) VALUES($1,$2,$3,$4,$5)",
                    [
                        ("600001", "2026-10-14T14:55:00+08:00", 8, 2, "2026-10-14 06:55:00"),
                        ("600001", "2026-10-15", 10, 3, "2026-10-20 06:55:00"),
                        ("600001", "2026-10-16T00:00:00+08:00", 15, 4, "2026-10-16 00:01:00"),
                        ("600002", "2026-10-15T14:55:00+08:00", 7, 2, "2026-10-15 06:56:00"),
                        ("600002", "2026-10-15T17:00:00+08:00", 20, 5, "2026-10-15 09:01:00"),
                    ],
                )
            assert await _load_valuation_snapshot(db, "600001", as_of_date=date(2026, 10, 15)) == {}
            visible = await _load_valuation_snapshot(db, "600002", as_of_date=date(2026, 10, 15))
            assert visible["pe_ratio"] == 7 and visible["as_of_date"] == date(2026, 10, 15)
        finally:
            await db.close()

    asyncio.run(exercise())


def test_daily_batch_persists_only_inputs_visible_at_the_signal_close():
    class Db:
        def __init__(self):
            self.saved = []
            self.cutoffs = []

        @asynccontextmanager
        async def acquire(self):
            yield self

        async def fetch(self, *args):
            return [{"latest": "2026-09-18"}]

        async def fetchrow(self, *args):
            return None

        async def get_klines(self, _code, limit):
            return [{"date": str(date(2026, 7, 1) + timedelta(days=i)), "close": 10 + i}
                    for i in range(80)]

        async def get_financials(self, _code, limit):
            return [{"report_date": "2026-06-30", "roe": 30, "pb_ratio": 5}]

        async def get_financial_as_of(self, code, as_of_date):
            self.cutoffs.append((code, as_of_date))
            return {"report_date": "2026-03-31", "roe": 15}

        async def get_stock_info(self, _code):
            return {"pe_ratio": 8, "pb_ratio": 2, "market_cap": 9e9}

        async def save_factor_values_batch(self, rows):
            self.saved.extend(rows)

    db = Db()
    result = asyncio.run(compute_batch_factors(
        BatchFactorRequest(codes=("600001",), factors=("quality", "value"), compute_ic=False), db=db,
    ))
    assert db.cutoffs == [("600001", date(2026, 9, 18))]
    assert db.saved[0]["values"] == {"quality": pytest.approx(0.2)}
    assert result.data["unmeasurable_counts"] == {"no_positive_valuation_multiple": 1}


class _HistoricalICDb:
    def __init__(self):
        end = date(2026, 10, 16)
        holidays = {date(2026, 9, 25), *(date(2026, 10, day) for day in range(1, 8))}
        self.sessions = [
            day for age in range(155, -1, -1)
            if (day := end - timedelta(days=age)).weekday() < 5 and day not in holidays
        ]
        self.codes = tuple(f"600{i:03d}" for i in range(13))
        self.cutoffs = []
        self.current_styles = []
        self.saved = []
        self.ic_saved = []

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetch(self, *args):
        return [{"latest": self.sessions[-1].isoformat()}]

    async def fetchrow(self, *args):
        return None

    async def get_klines(self, code, limit=252):
        i = self.codes.index(code)
        sessions = self.sessions
        if i == 11:
            sessions = [day for day in sessions if day != self.sessions[-6]]
        if i == 12:
            sessions = sessions[:-1]
        return [{"date": day.isoformat(), "close": 10 + index * (1 + i * 0.1)}
                for index, day in enumerate(sessions)]

    async def get_financial_as_of(self, code, as_of_date):
        self.cutoffs.append((code, as_of_date))
        if as_of_date == self.sessions[-1]:
            return {}
        return {"roe": 10 + self.codes.index(code), "industry": "合成行业"}

    async def get_stock_info(self, code):
        self.current_styles.append(code)
        return {"industry": "当前档案", "market_cap": 999_000_000}

    async def save_factor_values_batch(self, rows):
        self.saved.extend(rows)

    async def save_factor_ic(self, *args):
        self.ic_saved.append(args)


def test_ic_uses_one_signal_date_even_if_some_stocks_miss_a_session(monkeypatch):
    monkeypatch.delenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED", raising=False)
    db = _HistoricalICDb()
    result = asyncio.run(compute_batch_factors(BatchFactorRequest(
        codes=db.codes, factors=("quality",), ic_horizons=(5,),
    ), db=db)).data

    assert db.saved == []  # today's quality is missing for every stock
    assert {day for _, day in db.cutoffs if day != db.sessions[-1]} == {db.sessions[-6]}
    assert {code for code, day in db.cutoffs if day == db.sessions[-6]} == set(db.codes[:11])
    item = result["ic"]["horizon_5"]["quality"]
    assert item["signal_date"] == db.sessions[-6].isoformat()
    assert item["evaluation_date"] == db.sessions[-1].isoformat()
    assert item["sample_size"] == 11
    assert len(db.ic_saved) == 1 and db.ic_saved[0][2] == db.sessions[-1]


@pytest.mark.parametrize("batch_size", [4, 10, 13])
def test_scheduler_persists_one_ic_per_full_universe(monkeypatch, batch_size):
    from akshare_mcp import storage
    from akshare_mcp.services.factor_scheduler import FactorScheduler

    db = _HistoricalICDb()
    monkeypatch.setattr(storage, "get_db", lambda: db)
    monkeypatch.setenv("FACTOR_LLM_ENABLED", "0")
    monkeypatch.delenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED", raising=False)
    scheduler = FactorScheduler(universe=list(db.codes), factors=["quality"], batch_size=batch_size)
    scheduler._skip_dynamic_universe = True

    report = asyncio.run(scheduler.run_once())

    historical_ic = report["stages"]["batch_compute"]["historical_ic"]
    assert historical_ic["ic_history_source"] == "scheduler_fallback"
    name = historical_ic["ic_history_names"]["quality"]
    assert name != "quality"
    saved = [(key, horizon, day, count) for key, horizon, day, _, _, count in db.ic_saved]
    assert saved == [(name, str(h), db.sessions[-1], 11 if h == 5 else 12)
                     for h in (5, 10, 20, 60)]
    assert historical_ic["status"] == "measured"
    assert historical_ic["requested_code_count"] == 13
    assert historical_ic["ic"]["horizon_5"]["quality"]["sample_size"] == 11


def test_missing_price_on_signal_date_is_not_persisted_under_market_date():
    db = _HistoricalICDb()
    result = asyncio.run(compute_batch_factors(BatchFactorRequest(
        codes=(db.codes[-1],), factors=("momentum",), compute_ic=False,
    ), db=db)).data

    assert db.saved == []
    assert result["computed_count"] == 0
    assert result["unmeasurable_counts"] == {"no_bar_on_signal_date": 1}


def test_neutralized_ic_does_not_load_current_styles(monkeypatch):
    from akshare_mcp.services.factor_analysis import FactorAnalyzer

    monkeypatch.setenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED", "1")
    exposures = []
    original = FactorAnalyzer.calculate_ic_dual

    def record(*args, **kwargs):
        exposures.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(FactorAnalyzer, "calculate_ic_dual", staticmethod(record))
    db = _HistoricalICDb()
    result = asyncio.run(compute_batch_factors(BatchFactorRequest(
        codes=db.codes, factors=("quality",), persist=False, ic_horizons=(5,),
    ), db=db)).data

    assert not db.current_styles
    assert len(exposures) == 1
    assert set(exposures[0]["industry"]) == {"合成行业"}
    assert exposures[0]["market_cap"] is None
    assert result["ic"]["horizon_5"]["quality"]["neutralization"]["reason"] == "no_style_data"
