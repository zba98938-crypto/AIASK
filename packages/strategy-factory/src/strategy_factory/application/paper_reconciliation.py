"""Independent readback of a long-only paper ledger without external cash flows."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
import math
from zoneinfo import ZoneInfo

from ..contracts.evidence import instant, token

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def equal_amount(x, y):
    return all(
        type(n) in (int, float) and math.isfinite(n) for n in (x, y)
    ) and math.isclose(x, y, abs_tol=0.0001, rel_tol=0)


def audit_fills(trades, receipts):
    by_trade = {item["trade_id"]: item for item in receipts}
    if len(by_trade) != len(receipts) or set(by_trade) != {t["id"] for t in trades}:
        raise ValueError("audit_fill_coverage")
    for t in trades:
        item = by_trade[t["id"]]
        if (
            not token(item["fill_id"])
            or item["order_id"] != t["source_order_id"]
            or item["fill_side"] != t["trade_type"]
            or item["code"] != t["stock_code"]
            or any(
                item[k] != t[k]
                for k in (
                    "signal_id",
                    "position_id",
                    "strategy_id",
                    "account_id",
                    "quantity",
                    "price",
                    "amount",
                    "commission",
                )
            )
        ):
            raise ValueError("audit_fill_binding")
        # Mirrored ledger entries can agree on an impossible execution.
        price, quantity, fee = t["price"], t["quantity"], t["commission"]
        if (
            type(quantity) is not int
            or quantity <= 0
            or type(price) not in (int, float)
            or not math.isfinite(price)
            or price <= 0
            or type(fee) not in (int, float)
            or not math.isfinite(fee)
            or fee < 0
            or not equal_amount(t["amount"], quantity * price)
            or t["amount"] <= 0
        ):
            raise ValueError("audit_fill_economics")
        try:
            recorded, executed = instant(item["trade_time"]), instant(t["trade_time"])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("audit_fill_time") from exc
        if recorded != executed:
            raise ValueError("audit_fill_time")
    return by_trade


def position_balance(position, trades):
    balance = 0
    for trade in sorted(trades, key=lambda row: instant(row["trade_time"])):
        balance += (
            trade["quantity"] if trade["trade_type"] == "buy" else -trade["quantity"]
        )
        if balance < 0:
            raise ValueError("position_reconciliation")
    for side, prefix in (("buy", "entry"), ("sell", "exit")):
        leg = [t for t in trades if t["trade_type"] == side]
        if (
            position[prefix + "_shares"] != sum(t["quantity"] for t in leg)
            or not equal_amount(
                position[prefix + "_amount"], math.fsum(t["amount"] for t in leg)
            )
            or not equal_amount(
                position[prefix + "_commission"],
                math.fsum(t["commission"] for t in leg),
            )
        ):
            raise ValueError("position_reconciliation")
    if balance != position["remaining_shares"]:
        raise ValueError("position_reconciliation")
    return balance


def reconcile_ledger(ledger, trades, holdings, nav):
    """Rebuild each reported day's cash and the final marked position by symbol."""
    changes = defaultdict(list)
    exposure = defaultdict(int)
    for t in trades:
        day = instant(t["trade_time"]).astimezone(_SHANGHAI).date().isoformat()
        side = 1 if t["trade_type"] == "buy" else -1
        changes[day].append(-side * t["amount"] - t["commission"])
        exposure[t["stock_code"]] += side * t["quantity"]
    marks = {r["stock_code"]: r for r in holdings}
    if len(marks) != len(holdings):
        raise ValueError("holding_reconciliation")
    for code in exposure.keys() | marks.keys():
        row = marks.get(code)
        if row is None:
            if exposure[code]:
                raise ValueError("holding_reconciliation")
            continue
        if (
            row["quantity"] != exposure[code]
            or row["quantity"] < 0
            or (row["quantity"] and row["current_price"] <= 0)
            or not equal_amount(
                row["market_value"], row["quantity"] * row["current_price"]
            )
        ):
            raise ValueError("holding_reconciliation")
    dates = {r["nav_date"] for r in nav}
    if not nav or len(dates) != len(nav) or not changes.keys() <= dates:
        raise ValueError("cash_reconciliation")
    cash = ledger["initial_capital"]
    for snapshot in sorted(nav, key=lambda r: r["nav_date"]):
        day = snapshot["nav_date"]
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("nav_reconciliation")
        cash += math.fsum(changes.get(day, ()))
        if cash < -0.0001 or not equal_amount(snapshot["cash"], cash):
            raise ValueError("cash_reconciliation")
        if snapshot["market_value"] < 0 or not equal_amount(
            snapshot["total_value"], cash + snapshot["market_value"]
        ):
            raise ValueError("nav_reconciliation")
    if not equal_amount(cash, ledger["current_capital"]):
        raise ValueError("cash_reconciliation")
    value = math.fsum(row["market_value"] for row in holdings)
    if not equal_amount(value, snapshot["market_value"]) or not equal_amount(
        cash + value, ledger["total_value"]
    ):
        raise ValueError("nav_reconciliation")
    return cash - ledger["initial_capital"]
