"""The datacenter client and the sync that fills the empty market tables.

Everything here is offline: the report fetch is stubbed, so the contract is
asserted rather than observed. The properties under test are the ones that keep a
partial read from passing for a whole one, and keep a field the report does not
carry from being written as a number.
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from akshare_mcp.data_source import eastmoney_datacenter

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_sync():
    scripts = REPO_ROOT / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location(
        "_sync_market_fundamentals_probe", scripts / "data/sync/sync_market_fundamentals.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# the client
# --------------------------------------------------------------------------


def _stub(monkeypatch, pages, *, count):
    def _fake(report, page, **_kwargs):
        if page not in pages:
            raise OSError(f"page {page} not stubbed")
        return {"data": pages[page], "count": count}

    monkeypatch.setattr(eastmoney_datacenter, "_fetch_page", _fake)
    monkeypatch.setattr(eastmoney_datacenter.time, "sleep", lambda *_a: None)


def test_a_whole_report_reports_itself_complete(monkeypatch) -> None:
    _stub(monkeypatch, {1: [{"A": 1}, {"A": 2}]}, count=2)

    result = eastmoney_datacenter.fetch_report("RPT_LICO_FN_CPD")

    assert result["complete"] is True
    assert result["truncated"] is False
    assert result["failed_pages"] == []
    assert len(result["rows"]) == 2
    assert result["source"] == "eastmoney:RPT_LICO_FN_CPD"


def test_a_row_cap_is_reported_as_truncation_not_a_small_dataset(monkeypatch) -> None:
    """A cap must not be indistinguishable from the report simply being short."""

    _stub(monkeypatch, {1: [{"A": i} for i in range(10)]}, count=1000)

    result = eastmoney_datacenter.fetch_report("RPT_LICO_FN_CPD", max_rows=10)

    assert result["truncated"] is True
    assert result["complete"] is False
    assert len(result["rows"]) == 10


def test_a_failed_page_makes_the_read_incomplete_and_is_named(monkeypatch) -> None:
    _stub(monkeypatch, {1: [{"A": 1}], 3: [{"A": 3}]}, count=3)

    result = eastmoney_datacenter.fetch_report("RPT_LICO_FN_CPD", retries=1)

    assert result["complete"] is False
    assert result["failed_pages"] == [2]
    assert len(result["rows"]) == 2


def test_reading_nothing_raises_instead_of_returning_an_empty_dataset(monkeypatch) -> None:
    def _boom(*_args, **_kwargs):
        raise OSError("datacenter unreachable")

    monkeypatch.setattr(eastmoney_datacenter, "_fetch_page", _boom)
    monkeypatch.setattr(eastmoney_datacenter.time, "sleep", lambda *_a: None)

    with pytest.raises(RuntimeError, match="unavailable"):
        eastmoney_datacenter.fetch_report("RPT_LICO_FN_CPD", retries=1)


def test_paging_stops_at_the_reported_page_count(monkeypatch) -> None:
    asked: list[int] = []

    def _fake(report, page, **_kwargs):
        asked.append(page)
        return {"data": [{"A": page}], "count": 2}

    monkeypatch.setattr(eastmoney_datacenter, "_fetch_page", _fake)
    eastmoney_datacenter.fetch_report("RPT_LICO_FN_CPD", page_size=1, retries=1)

    assert asked == [1, 2]


# --------------------------------------------------------------------------
# the sync
# --------------------------------------------------------------------------


@pytest.fixture()
def ledger(tmp_path):
    """A database with only the columns the sync touches."""

    conn = sqlite3.connect(str(tmp_path / "ledger.sqlite3"))
    conn.executescript(
        """
        CREATE TABLE stocks (stock_code TEXT PRIMARY KEY, list_status TEXT DEFAULT 'L');
        CREATE TABLE financials (
            stock_code TEXT NOT NULL, report_date TEXT NOT NULL,
            revenue REAL, net_profit REAL, gross_margin REAL, net_margin REAL,
            debt_ratio REAL, current_ratio REAL, eps REAL, roe REAL, bvps REAL,
            roa REAL, revenue_growth REAL, profit_growth REAL,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (stock_code, report_date)
        );
        CREATE TABLE block_stocks (
            id INTEGER PRIMARY KEY, block_code TEXT NOT NULL, stock_code TEXT NOT NULL,
            stock_name TEXT, weight REAL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (block_code, stock_code)
        );
        CREATE TABLE market_blocks (
            id INTEGER PRIMARY KEY, block_code TEXT NOT NULL, block_name TEXT NOT NULL,
            block_type TEXT NOT NULL, stock_count INTEGER DEFAULT 0,
            avg_change_pct REAL, total_amount REAL, leader_code TEXT, leader_name TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE (block_code, block_type)
        );
        CREATE TABLE trading_dates (
            trade_date TEXT PRIMARY KEY, exchange TEXT DEFAULT 'SSE',
            is_open INTEGER DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        -- The registry the readers gate on: rows here, not rows in the data
        -- tables, decide whether a dataset counts as usable.
        CREATE TABLE tdx_data_completeness (
            data_key TEXT PRIMARY KEY, status TEXT NOT NULL, as_of_date TEXT,
            row_count INTEGER DEFAULT 0, detail TEXT DEFAULT '{}',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    conn.executemany("INSERT INTO stocks (stock_code) VALUES (?)", [("600519",), ("000001",)])
    conn.commit()
    yield conn
    conn.close()


_ARGS = SimpleNamespace(apply=True, financial_years=5, max_rows=0)


def _main_finance_rows():
    """One row of the F10 main-financial-indicator report, which carries every
    column `financials` stores."""

    return [
        {
            "SECURITY_CODE": "600519",
            "SECURITY_NAME_ABBR": "贵州茅台",
            "REPORT_DATE": "2026-06-30 00:00:00",
            "TOTALOPERATEREVE": 8.9e10,
            "PARENTNETPROFIT": 4.5e10,
            "XSMLL": 91.5,          # 销售毛利率 %
            "XSJLL": 50.6,          # 销售净利率 %
            "ZCFZL": 21.3,          # 资产负债率 %, stored as a fraction
            "LD": 3.4,              # 流动比率
            "EPSJB": 35.6,
            "ROEJQ": 17.2,
            "BPS": 200.0,
            "ZZCJLL": 12.1,         # 总资产净利率 %
            "TOTALOPERATEREVETZ": 9.1,
            "PARENTNETPROFITTZ": 8.4,
        },
        # Outside this project's universe: must not be written.
        {
            "SECURITY_CODE": "400001",
            "SECURITY_NAME_ABBR": "某新三板",
            "REPORT_DATE": "2026-06-30 00:00:00",
            "TOTALOPERATEREVE": 1.0,
        },
    ]


def _earnings_rows():
    """The earnings report, which is what carries the industry board."""

    return [
        {
            "SECURITY_CODE": "600519",
            "SECURITY_NAME_ABBR": "贵州茅台",
            "REPORTDATE": "2026-06-30 00:00:00",
            "BOARD_CODE": "BK0477",
            "BOARD_NAME": "酿酒行业",
        },
        {
            "SECURITY_CODE": "400001",
            "SECURITY_NAME_ABBR": "某新三板",
            "REPORTDATE": "2026-06-30 00:00:00",
            "BOARD_CODE": "BK0001",
            "BOARD_NAME": "别的行业",
        },
    ]


def test_financials_map_all_fourteen_columns_from_one_report(ledger, monkeypatch) -> None:
    """The four balance-sheet and profitability columns are populated, and
    `debt_ratio` is converted because its consumers read it as a fraction."""

    sync = _load_sync()
    monkeypatch.setattr(
        sync,
        "_report",
        lambda *_a, **_k: {"rows": _main_finance_rows(), "source": "eastmoney:test",
                           "complete": True, "truncated": False, "failed_pages": []},
    )

    report = sync.sync_financials(ledger, _ARGS)

    stored = ledger.execute(
        "SELECT revenue, net_profit, gross_margin, net_margin, debt_ratio, current_ratio, "
        "eps, roe, bvps, roa, revenue_growth, profit_growth FROM financials WHERE stock_code='600519'"
    ).fetchone()
    assert stored[0] == pytest.approx(8.9e10)
    assert stored[1] == pytest.approx(4.5e10)
    assert stored[2] == pytest.approx(91.5)
    assert stored[3] == pytest.approx(50.6)
    # 21.3% in the report, 0.213 in the table: `1.0 - debt_ratio` only means
    # anything on a fraction, and every consumer reads it that way.
    assert stored[4] == pytest.approx(0.213)
    assert stored[5] == pytest.approx(3.4)
    assert stored[6] == pytest.approx(35.6)
    assert stored[7] == pytest.approx(17.2)
    assert stored[8] == pytest.approx(200.0)
    assert stored[9] == pytest.approx(12.1)
    assert stored[10] == pytest.approx(9.1)
    assert stored[11] == pytest.approx(8.4)
    assert report["unmapped_columns"] == []
    # Only this project's universe is written.
    assert ledger.execute("SELECT count(*) FROM financials").fetchone()[0] == 1
    assert report["skipped_out_of_universe"] == 1


def test_a_second_run_updates_the_columns_it_added(ledger, monkeypatch) -> None:
    """The production path is a conflict, not an insert.

    The first version of this change updated the mapping but not the upsert's
    ``DO UPDATE`` list, so the four new columns were written only for rows that
    did not exist yet — 18 of 119,837. Every existing row kept its NULL, and the
    test passed because a fresh test database never hits the conflict branch.
    """

    sync = _load_sync()
    rows = _main_finance_rows()
    monkeypatch.setattr(
        sync,
        "_report",
        lambda *_a, **_k: {"rows": rows, "source": "eastmoney:test",
                           "complete": True, "truncated": False, "failed_pages": []},
    )

    # First run inserts the row.
    sync.sync_financials(ledger, _ARGS)
    # Somebody else's older sync had left these columns empty.
    ledger.execute(
        "UPDATE financials SET net_margin=NULL, debt_ratio=NULL, current_ratio=NULL, roa=NULL "
        "WHERE stock_code='600519'"
    )
    ledger.commit()

    # Second run must fill them in on the conflict path.
    sync.sync_financials(ledger, _ARGS)

    stored = ledger.execute(
        "SELECT net_margin, debt_ratio, current_ratio, roa FROM financials WHERE stock_code='600519'"
    ).fetchone()
    assert stored == (pytest.approx(50.6), pytest.approx(0.213), pytest.approx(3.4), pytest.approx(12.1))


def test_a_missing_debt_ratio_stays_null_rather_than_becoming_zero(ledger, monkeypatch) -> None:
    """A zero debt ratio passes every leverage ceiling; absence must not."""

    sync = _load_sync()
    rows = _main_finance_rows()
    rows[0]["ZCFZL"] = None
    monkeypatch.setattr(
        sync,
        "_report",
        lambda *_a, **_k: {"rows": rows, "source": "eastmoney:test",
                           "complete": True, "truncated": False, "failed_pages": []},
    )

    sync.sync_financials(ledger, _ARGS)

    assert ledger.execute(
        "SELECT debt_ratio FROM financials WHERE stock_code='600519'"
    ).fetchone()[0] is None


def test_blocks_write_membership_and_the_board_that_holds_it(ledger, monkeypatch) -> None:
    sync = _load_sync()
    monkeypatch.setattr(
        sync,
        "_report",
        lambda *_a, **_k: {"rows": _earnings_rows(), "source": "eastmoney:test",
                           "complete": True, "truncated": False, "failed_pages": []},
    )

    report = sync.sync_blocks_from_finance(ledger, _ARGS)

    assert ledger.execute("SELECT block_code, stock_code FROM block_stocks").fetchall() == [("BK0477", "600519")]
    board = ledger.execute(
        "SELECT block_name, block_type, stock_count FROM market_blocks WHERE block_code='BK0477'"
    ).fetchone()
    assert board == ("酿酒行业", "industry", 1)
    assert report["stocks_with_a_board"] == 1
    assert report["boards"] == 1


def test_calendar_is_derived_from_the_prices_it_describes(ledger) -> None:
    """The calendar comes from the klines, so it cannot disagree with them."""

    sync = _load_sync()
    ledger.executescript(
        """
        CREATE TABLE kline_1d (time TEXT NOT NULL, code TEXT NOT NULL, close REAL, PRIMARY KEY (time, code));
        INSERT INTO kline_1d (time, code, close) VALUES
            ('2026-10-13T15:00:00+08:00', '600519', 1.0),
            ('2026-10-13T15:00:00+08:00', '000001', 1.0),
            ('2026-10-15T15:00:00+08:00', '600519', 1.0);
        """
    )
    ledger.commit()

    report = sync.sync_calendar(ledger, apply=True)

    assert report["derived_dates"] == 2
    assert ledger.execute("SELECT trade_date FROM trading_dates ORDER BY 1").fetchall() == [
        ("20261013",),
        ("20261015",),
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("calendar,blocks", ["calendar", "blocks"]),
        # `margin_detail` and `north` were added when their sources were found:
        # per-security margin from RPTA_WEB_RZRQ_GGMX and the mutual-market flows
        # from RPT_MUTUAL_DEAL_HISTORY.
        ("all", ["calendar", "kline_change_pct", "financials", "fundflow", "dragon",
                 "blocks", "margin", "margin_detail", "north"]),
    ],
)
def test_category_selection(raw: str, expected: list[str]) -> None:
    assert _load_sync()._selected(raw) == expected


def test_an_unknown_category_is_refused() -> None:
    with pytest.raises(SystemExit, match="unknown category"):
        _load_sync()._selected("calendar,stocks")


def test_incomplete_financial_and_industry_reports_have_no_side_effects(ledger, monkeypatch):
    sync = _load_sync()
    for key, rows, worker, table in (
        ('financials', _main_finance_rows(), sync.sync_financials, 'financials'),
        ('blocks', _earnings_rows(), sync.sync_blocks_from_finance, 'market_blocks'),
    ):
        for metadata in ({'complete': False}, {'truncated': True}, {'failed_pages': [2]}, {'duplicate_rows': 1}):
            data = {'rows': rows, 'source': 'eastmoney:test', 'complete': True,
                    'truncated': False, 'failed_pages': [], **metadata}
            monkeypatch.setattr(sync, '_report', lambda *a, **kw: data)
            before = ledger.total_changes
            reported = worker(ledger, _ARGS)
            assert reported['category'] == key
            assert not reported['complete'] and reported['written'] == 0
            assert ledger.total_changes == before
            assert ledger.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0


def test_financial_window_rejects_overlap_and_failed_tail(ledger, monkeypatch):
    from datetime import date
    from urllib.parse import unquote

    sync = _load_sync()
    args = SimpleNamespace(apply=True, financial_years=1, financial_window='quarter', max_rows=0)
    monkeypatch.setattr(sync, '_financial_today', lambda: date(2027, 4, 5))
    calls = []

    def get_report(name, **kw):
        calls.append(unquote(kw['filter_expression']))
        assert name == 'RPT_F10_FINANCE_MAINFINADATA'
        assert kw['sort_columns'] == 'REPORT_DATE,SECURITY_CODE'
        assert 'TOTALOPERATEREVE' in kw['columns'] and 'ZCFZL' in kw['columns']
        row = dict(_main_finance_rows()[0], REPORT_DATE='2026-03-31')
        return {'source': 'eastmoney:test', 'rows': [row], 'complete': True,
                'failed_pages': [], 'truncated': False}

    monkeypatch.setattr(sync, '_report', get_report)
    result = sync.sync_financials(ledger, args)
    assert calls == ["&filter=(REPORT_DATE>='2026-01-01')(REPORT_DATE<'2026-04-01')",
                     "&filter=(REPORT_DATE>='2026-04-01')(REPORT_DATE<'2026-07-01')"]
    assert not result['complete'] and result['written'] == 0
    assert result['windows'][-1]['reason'] == 'outside_period'
    assert ledger.execute('SELECT count(*) FROM financials').fetchone()[0] == 0
    calls.clear()

    def missing_page(name, **kw):
        report = get_report(name, **kw)
        if len(calls) == 2:
            report.update(complete=False, failed_pages=[2], rows=[])
        return report

    monkeypatch.setattr(sync, '_report', missing_page)
    result = sync.sync_financials(ledger, args)
    assert result['written'] == 0 and result['failed_pages'] == [2]
    assert len(calls) == 2 and not result['complete']
    assert ledger.execute('SELECT count(*) FROM financials').fetchone()[0] == 0


def test_financial_quarters_join_once_and_keep_prior_values(ledger, monkeypatch):
    from datetime import date
    from urllib.parse import unquote

    sync = _load_sync()
    args = SimpleNamespace(apply=True, financial_years=1, financial_window='quarter', max_rows=0)
    monkeypatch.setattr(sync, '_financial_today', lambda: date(2027, 3, 31))
    calls = []

    def get_report(name, **kw):
        calls.append(unquote(kw['filter_expression']))
        period = ('2026-03-31', '2026-06-30', '2026-09-30', '2026-12-31', '2027-03-31')[(len(calls) - 1) % 5]
        row = dict(_main_finance_rows()[0], REPORT_DATE=period)
        if len(calls) > 5:
            row.update(TOTALOPERATEREVE=None, PARENTNETPROFIT=None)
        return {'rows': [row], 'source': 'eastmoney:test', 'complete': True,
                'failed_pages': [], 'truncated': False}

    monkeypatch.setattr(sync, '_report', get_report)
    for _ in range(2):
        result = sync.sync_financials(ledger, args)
        assert result['complete'] and result['written'] == 5
    assert calls[-1].endswith("(REPORT_DATE<'2027-04-01')")
    assert ledger.execute('SELECT count(*),count(revenue),count(net_profit) FROM financials').fetchone() == (5, 5, 5)


def test_two_variants_of_one_financial_period_are_refused(ledger, monkeypatch):
    sync = _load_sync()
    row = _main_finance_rows()[0]
    monkeypatch.setattr(sync, '_report', lambda *a, **kw: {
        'rows': [row, dict(row, EPSJB=1)], 'source': 'eastmoney:test', 'complete': True,
        'failed_pages': [], 'truncated': False,
    })
    result = sync.sync_financials(ledger, _ARGS)
    assert not result['complete'] and result['written'] == 0
    assert ledger.execute('SELECT count(*) FROM financials').fetchone()[0] == 0


def test_financial_date_reads_complete_period_in_small_pages(ledger, monkeypatch):
    from datetime import date
    from urllib.parse import unquote

    sync = _load_sync()
    monkeypatch.setattr(sync, '_financial_today', lambda: date(2026, 12, 30))
    args = sync.parse_args(['--apply', '--what', 'financials', '--financial-report-date', '2026-09-30'])
    row = dict(_main_finance_rows()[0], REPORT_DATE='2026-09-30')

    def get_report(name, **kw):
        assert name == 'RPT_F10_FINANCE_MAINFINADATA'
        assert kw['page_size'] == 50
        assert unquote(kw['filter_expression']) == "&filter=(REPORT_DATE='2026-09-30')"
        return {'rows': [row], 'source': 'eastmoney:test', 'complete': True,
                'failed_pages': [], 'truncated': False}

    monkeypatch.setattr(sync, '_report', get_report)
    result = sync.sync_financials(ledger, args)
    assert result['complete'] and result['written'] == 1
    assert ledger.execute('SELECT report_date FROM financials').fetchall() == [('2026-09-30',)]

    row['REPORT_DATE'] = '2026-03-31'
    result = sync.sync_financials(ledger, args)
    assert not result['complete'] and result['written'] == 0
    assert result['windows'][0]['reason'] == 'outside_period'
    assert ledger.execute('SELECT report_date FROM financials').fetchall() == [('2026-09-30',)]


def test_financial_sync_keeps_observed_versions_for_session_close(tmp_path, monkeypatch):
    import asyncio
    from datetime import date, datetime, timezone

    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    async def exercise():
        sync = _load_sync()
        path = tmp_path / 'versions.sqlite3'
        db = SQLiteAdapter(path)
        await db.initialize()
        try:
            row = dict(_main_finance_rows()[0], NOTICE_DATE='2026-08-03 00:00:00',
                       UPDATE_DATE='2026-08-03 00:00:00')
            observations = iter(datetime(2026, 8, day, hour, tzinfo=timezone.utc)
                                for day, hour in [(4, 8), (6, 6), (7, 6), (8, 6)])
            monkeypatch.setattr(sync, '_financial_observed_at', lambda: next(observations))
            def report(*args, **kwargs):
                assert {'NOTICE_DATE', 'UPDATE_DATE'} <= set(kwargs['columns'].split(','))
                return {'rows': [row], 'source': 'eastmoney:test', 'complete': True,
                        'failed_pages': [], 'truncated': False}

            monkeypatch.setattr(sync, '_report', report)
            with sqlite3.connect(path) as writer:
                writer.execute("INSERT INTO stocks(stock_code,stock_name) VALUES ('600519','测试股票')")
                writer.commit()
                writer.execute("INSERT INTO financials(stock_code,report_date,eps) VALUES ('600519','2026-03-31',1)")
                writer.commit()

                assert not await db.get_financial_as_of('600519', date(2026, 7, 1))
                assert sync.sync_financials(writer, _ARGS)['written'] == 1
                assert not await db.market.get_financial_as_of('600519', date(2026, 8, 3))
                assert not await db.get_financial_as_of('600519', date(2026, 8, 4))
                first = await db.get_financial_as_of('600519', date(2026, 8, 5))
                assert first['eps'] == 35.6 and first['notice_date'] == '2026-08-03'

                row.update(EPSJB=39.0, UPDATE_DATE='2026-08-06 00:00:00')
                assert sync.sync_financials(writer, _ARGS)['written'] == 1
                assert (await db.get_financial_as_of('600519', date(2026, 8, 6)))['eps'] == 35.6
                assert (await db.get_financial_as_of('600519', date(2026, 8, 7)))['eps'] == 39.0
                assert await db.get_financial_as_of('600519', date(2026, 8, 5)) == first

                row.update(EPSJB=40.0, NOTICE_DATE=None)
                assert sync.sync_financials(writer, _ARGS)['written'] == 1
                assert (await db.get_financials('600519'))[0]['eps'] == 40.0
                assert (await db.get_financial_as_of('600519', date(2026, 8, 10)))['eps'] == 39.0

                row.update(EPSJB=39.0, NOTICE_DATE='2026-08-03 00:00:00')
                assert sync.sync_financials(writer, _ARGS)['written'] == 1
                assert writer.execute('SELECT count(*) FROM financial_report_versions').fetchone() == (2,)
        finally:
            await db.close()

    asyncio.run(exercise())


@pytest.mark.parametrize('day', ['2026-08-01', '2026-02-30', '2026-12-31'])
def test_financial_date_refuses_invalid_or_future_dates(monkeypatch, day):
    from datetime import date

    sync = _load_sync()
    monkeypatch.setattr(sync, '_financial_today', lambda: date(2026, 12, 30))
    with pytest.raises(SystemExit) as caught:
        sync.parse_args(['--what', 'financials', '--financial-report-date', day])
    assert caught.value.code == 2
