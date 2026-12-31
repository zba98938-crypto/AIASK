"""Reconcile paired long-only portfolios over a preregistered trading calendar."""

import math
from statistics import fmean, stdev
from datetime import timedelta
from zoneinfo import ZoneInfo

from ..domain.trading_calendar import VERIFIED_YEARS, get_trading_calendar


_SHANGHAI = ZoneInfo("Asia/Shanghai")


def market_sessions(start, end):
    first = start.astimezone(_SHANGHAI).date()
    last = end.astimezone(_SHANGHAI).date()
    if not set(range(first.year, last.year + 1)) <= VERIFIED_YEARS:
        return []
    calendar = get_trading_calendar()
    days = []
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        if day.weekday() < 5 and calendar.is_trading_day(day):
            days.append(day.isoformat())
    return days


def number(x):
    if type(x) not in (float, int) or not math.isfinite(x):
        raise ValueError("invalid_amount")
    return x


def metrics(rows, dates, capital):
    if sorted(rows) != dates:
        raise ValueError("calendar_mismatch")
    balance = peak = capital
    drawdown = utilization = total_cost = 0
    returns = []
    for day in dates:
        row = rows[day]
        gross, cost, used, capacity = [
            number(row[k]) for k in ("gross_pnl", "cost", "invested", "capacity")
        ]
        if cost < 0 or not 0 <= used <= min(balance, capacity):
            raise ValueError("cash_or_capacity")
        utilization = max(utilization, used / balance)
        returns.append((gross - cost) / balance)
        total_cost += cost
        balance = number(balance + gross - cost)
        if balance <= 0:
            raise ValueError("insolvent")
        peak = max(peak, balance)
        drawdown = max(drawdown, 1 - balance / peak)
    sigma = stdev(returns)
    return dict(
        net_pnl=balance - capital,
        cost=total_cost,
        total_return=balance / capital - 1,
        max_drawdown=drawdown,
        peak_utilization=utilization,
        daily_sharpe=fmean(returns) / sigma if sigma else None,
    ), returns


def reconcile(manifest, portfolio, start, end, when):
    try:
        dates = manifest["trading_days"]
        capital = number(manifest["initial_capital"])
        if (
            capital <= 0
            or len(dates) < manifest["min_common"]
            or when < end
            or dates != market_sessions(start, end)
        ):
            raise ValueError("invalid_calendar_or_capital")
        before, x = metrics(portfolio["before"], dates, capital)
        after, y = metrics(portfolio["after"], dates, capital)
        net = number(after["net_pnl"] - before["net_pnl"])
        result = dict(
            before=before,
            after=after,
            net=net,
            joint_loss=sum(i < 0 and j < 0 for i, j in zip(x, y)),
            days=len(dates),
        )
        if "net" in portfolio and not math.isclose(
            number(portfolio["net"]), net, rel_tol=1e-12, abs_tol=1e-9
        ):
            result["error"] = "net_mismatch"
        return result
    except (KeyError, TypeError, ValueError, OverflowError):
        return dict(net=None, error="invalid_portfolio_evidence")
