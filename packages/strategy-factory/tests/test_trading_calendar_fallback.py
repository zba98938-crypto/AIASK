"""The built-in holiday fallback must agree with the market.

Neither optional calendar package is installed here, so `TradingCalendar` always
falls back to a hand-maintained holiday list — and `factory_scheduler` gates a whole
factory run on `is_trading_day`. A wrong answer is not cosmetic: the list had
`2026-10-08` as a holiday while the market traded 5,561 symbols that day, was missing
`2026-09-25` so a closed Friday read as open, and the fallback returned True for
调休 workdays, making four weekend days look like sessions.

Every expectation below is anchored to evidence the project already stores: a bar
exists only on a day the market traded, and the exchange published margin figures
for the dates quoted. `scripts/diagnostics/check_trading_calendar_agreement.py` re-derives the
whole comparison.
"""

from __future__ import annotations

import datetime

import pytest

from strategy_factory.domain.trading_calendar import TradingCalendar


@pytest.fixture()
def calendar() -> TradingCalendar:
    """The built-in fallback specifically, not an optional package if one appears."""

    cal = TradingCalendar()
    cal._external_calendar = None
    return cal


class TestTheWorkdayOverride:
    """A 调休 workday is a working day for people, not a session for the exchange."""

    @pytest.mark.parametrize(
        "day",
        ["2026-02-14", "2026-02-28", "2026-09-27", "2026-10-10"],
    )
    def test_a_調休_weekend_is_not_a_trading_day(self, calendar, day):
        """All four are weekends the government designated as workdays.

        Measured: `kline_1d` holds no bar on any Saturday or Sunday in 2026, and the
        exchange's margin feed published nothing for 2026-10-10 or 2026-09-27.
        """

        assert calendar.is_trading_day(datetime.date.fromisoformat(day)) is False

    def test_an_ordinary_weekday_is_still_a_trading_day(self, calendar):
        assert calendar.is_trading_day(datetime.date(2026, 10, 16)) is True


class TestTheHolidayList:
    def test_a_listed_holiday_is_closed(self, calendar):
        assert calendar.is_trading_day(datetime.date(2026, 10, 1)) is False

    def test_the_first_day_back_after_national_day_is_open(self, calendar):
        """`2026-10-08` was listed as a holiday; the market traded.

        Evidence: 5,561 codes carry a bar that day, and the exchange's margin feed
        published figures for it. The National Day range runs to 10-07.
        """

        assert calendar.is_trading_day(datetime.date(2026, 10, 8)) is True

    def test_mid_autumn_2026_is_closed(self, calendar):
        """`2026-09-25` was absent from the list and read as open; no bar exists."""

        assert calendar.is_trading_day(datetime.date(2026, 9, 25)) is False


class TestNextTradingDay:
    def test_it_skips_a_weekend_and_lands_on_a_session(self, calendar):
        """2026-10-16 is a Friday, so the next session is Monday the 19th."""
        assert calendar.next_trading_day(datetime.date(2026, 10, 16)) == datetime.date(2026, 10, 19)

    def test_it_skips_a_调休_weekend_too(self, calendar):
        """2026-10-09 is a Friday; the 10th is a workday but not a session."""
        assert calendar.next_trading_day(datetime.date(2026, 10, 9)) == datetime.date(2026, 10, 12)


def test_cross_check_combines_independent_sources_and_filters_known_pollution(tmp_path):
    """Exercise the diagnostic on a fixture. Live market agreement remains an ops check."""
    import json
    import sqlite3
    import subprocess
    import sys
    from contextlib import closing
    from pathlib import Path

    snapshot = tmp_path / "fixture.sqlite"
    with closing(sqlite3.connect(snapshot)) as conn, conn:
        conn.execute("CREATE TABLE kline_1d(time TEXT, code TEXT)")
        conn.execute("CREATE TABLE margin_market_flow(trade_date TEXT)")
        conn.executemany("INSERT INTO kline_1d VALUES (?, ?)", [
            ("2026-06-16 15:00:00", "A"), ("2026-06-16", "B"),
            ("2026-06-17", "C"), ("2026-06-19", "600519"),
            ("2026-06-19", "600519"), ("2026-06-19", "000001"),
        ])
        conn.executemany("INSERT INTO margin_market_flow VALUES (?)", [
            ("2026-06-17",), ("2026-06-18",), ("2026-06-18",),
        ])
    script = Path(__file__).resolve().parents[3] / "scripts/diagnostics/check_trading_calendar_agreement.py"

    def check(expected):
        result = subprocess.run([
            sys.executable, "-B", str(script), "--db", str(snapshot), "--json", "--strict",
            "--from", "2026-06-16", "--to", "2026-06-19",
        ], cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == expected, result.stderr
        return json.loads(result.stdout)

    report = check(0)
    assert report["agree"] and report["attested_trading_days"] == 3
    assert report["from_bars"] == report["from_exchange"] == 2
    assert sorted(report["excluded_as_test_pollution"]) == ["2026-06-19/000001", "2026-06-19/600519"]
    with closing(sqlite3.connect(snapshot)) as conn, conn:
        conn.execute("INSERT INTO kline_1d VALUES ('2026-06-19', 'other')")
    conflict = check(1)
    assert conflict["reason"] == "calendar_disagreement"
    assert conflict["said_closed_but_traded"] == ["2026-06-19"]
