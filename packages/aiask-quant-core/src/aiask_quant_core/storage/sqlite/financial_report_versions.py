"""Storage shared by the financial sync and the point-in-time reader."""

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

FINANCIAL_REPORT_VERSIONS_DDL = """
CREATE TABLE IF NOT EXISTS financial_report_versions (
    stock_code TEXT NOT NULL,
    report_date TEXT NOT NULL,
    notice_date TEXT NOT NULL,
    source_update_date TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    facts_json TEXT NOT NULL,
    PRIMARY KEY (stock_code, report_date, source, observed_at)
);
"""


def utc_timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("observation time must have an explicit time zone")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def shanghai_close(day: date) -> datetime:
    return datetime.combine(day, time(15), tzinfo=ZoneInfo("Asia/Shanghai"))
