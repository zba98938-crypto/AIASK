"""Public exchange calendar for data providers and factory hosts."""

from datetime import date, timedelta

from ..domain.trading_calendar import VERIFIED_YEARS, _KNOWN_HOLIDAYS, get_trading_calendar


def is_verified_session(day: date) -> bool:
    """Whether the maintained A-share calendar confirms this exchange session."""
    return day.year in VERIFIED_YEARS and day.weekday() < 5 and day not in _KNOWN_HOLIDAYS


def verified_sessions_between(start: date, end: date) -> list[date]:
    """Return every verified session in an inclusive date range."""
    days = []
    while start <= end:
        if is_verified_session(start):
            days.append(start)
        start += timedelta(days=1)
    return days


def previous_verified_sessions(end: date, count: int) -> list[date]:
    """Return sessions before an open end date, newest first.

    A partial history must never be read as an exact exchange-session horizon.
    """
    if not is_verified_session(end):
        return []
    result = []
    cursor = end
    while len(result) < count:
        cursor -= timedelta(days=1)
        if cursor.year not in VERIFIED_YEARS:
            break
        if is_verified_session(cursor):
            result.append(cursor)
    return result


__all__ = ["get_trading_calendar", "is_verified_session", "previous_verified_sessions", "verified_sessions_between"]
