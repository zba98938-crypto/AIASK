from datetime import date
from unittest.mock import patch

from akshare_mcp.data_source import eastmoney_datacenter as dc
from akshare_mcp.services.market_data_sync.daily import _closed_daily_rows


def test_daily_rows_exclude_scheduled_close_and_future():
    rows = [{"date": f"2026-12-{day}T15:00:00+08:00"} for day in (29, 30, 31)]
    assert _closed_daily_rows(rows, date(2026, 12, 29)) == rows[:1]
    assert _closed_daily_rows(rows, date(2026, 12, 28)) == []


def test_outage_stops_after_three_failed_pages():
    first = {"count": 1000, "data": [{"n": 1}]}
    with patch.object(dc, "TRANSPORTS", ("direct",)), patch.object(dc.time, "sleep"), patch.object(
        dc, "_fetch_page", side_effect=[first] + [RuntimeError("busy")] * 3
    ) as fetch:
        report = dc.fetch_report("RPTA_WEB_RZRQ_GGMX", retries=1)
    assert fetch.call_count == 4
    assert report["failed_pages"] == [2, 3, 4]
    assert report["truncated"] and not report["complete"]


def test_page_limit_and_premature_empty_do_not_certify_coverage():
    first = {"count": 2, "data": [{"n": 1}]}
    for pages in ([first], [first, {"data": []}], [first, first]):
        with patch.object(dc, "_fetch_page", side_effect=pages):
            report = dc.fetch_report("RPTA_WEB_RZRQ_GGMX", max_pages=len(pages))
        assert report["truncated"] and not report["complete"]
