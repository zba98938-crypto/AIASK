"""Trace one offline paper strategy using a single read-only SQLite snapshot."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from ..application.paper_reconciliation import (
    audit_fills,
    equal_amount,
    position_balance,
    reconcile_ledger,
)
from ..contracts.evidence import digest, token


def _walk(edges, start):
    found, stack = set(), [start]
    while stack:
        for key in edges.get(stack.pop(), ()):
            if key not in found:
                found.add(key)
                stack.append(key)
    return sorted(found)


def _read(db, sid, focus):
    children, parents = defaultdict(set), defaultdict(set)

    def edge(a, b):
        children[a].add(b)
        parents[b].add(a)

    def rows(table, field="strategy_id", value=sid):
        return [
            dict(row)
            for row in db.execute(f"SELECT * FROM {table} WHERE {field}=?", (value,))
        ]

    def single(table, field="strategy_id", value=sid):
        records = rows(table, field, value)
        if len(records) != 1:
            raise ValueError("missing_or_ambiguous_" + table)
        return records[0]

    strategy = single("strategies", "id")
    params = json.loads(strategy["params"])
    version = params.get("tested_object_hash")
    execution = params.get("execution_contract_hash")
    factor = params.get("factor_execution") or {}
    event = params.get("event_input_refs") or {}
    if not token(version) or not token(execution):
        raise ValueError("unbound_version")
    strategy_key = "strategy:" + sid
    version_key = "version:" + version
    edge(version_key, strategy_key)
    if factor.get("factor_key"):
        from aiask_quant_core.factor_timing import compile_timing_experiment

        compile_timing_experiment(params)
        edge("mining_run:" + factor["mining_run_id"], "factor:" + factor["factor_key"])
        edge("factor:" + factor["factor_key"], version_key)
    if event.get("source_doc_uids") and event.get("event_anchor_id"):
        for uid in event["source_doc_uids"]:
            edge("document:" + uid, "event:" + event["event_anchor_id"])
        edge("event:" + event["event_anchor_id"], version_key)
    if not parents[version_key]:
        raise ValueError("input_refs_missing")
    expected_hash = digest(
        [params.get("factor_execution"), params.get("event_input_refs")]
    )
    account = single("strategy_incubation_accounts")["account_id"]
    ledger = single("paper_accounts", "id", account)
    if ledger["strategy_id"] != sid:
        raise ValueError("account_binding")
    edge(strategy_key, "account:" + account)
    signals = {str(r["id"]): r for r in rows("strategy_signals")}
    orders = {str(r["id"]): r for r in rows("paper_orders")}
    positions = {r["position_id"]: r for r in rows("strategy_trade_positions")}
    fills = defaultdict(list)
    for key, signal in signals.items():
        meta = json.loads(signal["signal_metadata"])
        if (
            meta.get("signal_source_kind") != "native"
            or meta.get("tested_object_hash") != version
            or meta.get("execution_contract_hash") != execution
            or meta.get("input_hash") != expected_hash
            or signal["code"] not in params.get("target_symbols", [])
        ):
            raise ValueError("signal_binding")
        edge(strategy_key, "signal:" + key)
        for obs in rows("signal_forward_returns", "signal_id", signal["id"]):
            edge("signal:" + key, "forward:" + str(obs["id"]))
    waiting = []
    for key, order in orders.items():
        signal = signals.get(str(order["signal_id"]))
        if (
            order["account_id"] != account
            or order["direction"] not in {"buy", "sell"}
            or order["shares"] <= 0
            or not signal
            or signal["code"] != order["code"]
            or signal["signal_date"] != order["signal_date"]
            or (1 if order["direction"] == "buy" else -1) != signal["signal"]
        ):
            raise ValueError("order_binding")
        edge("signal:" + str(order["signal_id"]), "order:" + key)
        edge("account:" + account, "order:" + key)
        if order["status"] != "filled":
            waiting.append(
                dict(order_id=key, status=order["status"], reason=order["reason"])
            )
    transactions = rows("paper_trades")
    for trade in transactions:
        key = str(trade["source_order_id"])
        order = orders.get(key)
        position = positions.get(trade["position_id"])
        if (
            not order
            or not position
            or trade["account_id"] != account
            or position["account_id"] != account
            or trade["signal_id"] != order["signal_id"]
            or order["position_id"] != trade["position_id"]
            or trade["trade_type"] != order["direction"]
            or order["code"] != trade["stock_code"]
            or position["code"] != order["code"]
            or trade["price"] <= 0
            or trade["quantity"] <= 0
            or trade["commission"] < 0
            or not equal_amount(trade["amount"], trade["quantity"] * trade["price"])
        ):
            raise ValueError("trade_binding")
        fills[key].append(trade)
        edge("order:" + key, "trade:" + trade["id"])
        edge("trade:" + trade["id"], "position:" + trade["position_id"])
    audits = audit_fills(
        transactions,
        [
            dict(r)
            for r in db.execute(
                "SELECT * FROM strategy_trade_position_fills WHERE strategy_id=? OR account_id=?",
                (sid, account),
            )
        ],
    )
    for trade_id, receipt in audits.items():
        edge("trade:" + trade_id, "fill:" + receipt["fill_id"])
        edge("fill:" + receipt["fill_id"], "position:" + receipt["position_id"])
    for key, order in orders.items():
        shares = sum(x["quantity"] for x in fills[key])
        if shares > order["shares"] or (
            order["status"] == "filled"
            and (
                shares != order["shares"]
                or not equal_amount(
                    sum(x["amount"] for x in fills[key]), order["price"] * shares
                )
                or not equal_amount(
                    sum(x["commission"] for x in fills[key]), order["commission"]
                )
            )
        ):
            raise ValueError("fill_reconciliation")
    closed = 0
    for key, position in positions.items():
        trades = [t for t in transactions if t["position_id"] == key]
        balance = position_balance(position, trades)
        if position["status"] != "closed":
            waiting.append(dict(position_id=key, status=position["status"]))
            continue
        closed += 1
        pnl = sum(
            t["amount"] * (1 if t["trade_type"] == "sell" else -1) - t["commission"]
            for t in trades
        )
        if (
            not trades
            or balance
            or position["remaining_shares"]
            or not equal_amount(pnl, position["realized_pnl"])
        ):
            raise ValueError("position_reconciliation")
        edge("position:" + key, "ledger:" + account)
    nav = rows("paper_nav", "account_id", account)
    net = reconcile_ledger(
        ledger, transactions, rows("paper_positions", "account_id", account), nav
    )
    if focus not in children and focus not in parents:
        raise ValueError("unknown_focus")
    edges = sorted((a, b) for a, targets in children.items() for b in targets)
    return dict(
        strategy_id=sid,
        focus=focus,
        ancestors=_walk(parents, focus),
        descendants=_walk(children, focus),
        edges=edges,
        status="reconciled" if closed and not waiting else "pending",
        closed_round_trips=closed,
        net_pnl=round(net, 4) if closed and not waiting else None,
        unresolved=waiting,
        version=version,
        execution_contract_hash=execution,
        paper_only=True,
        business_accepted=0,
    )


def trace(path, strategy_id, focus):
    with closing(
        sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return _read(db, strategy_id, focus)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("strategy_id")
    parser.add_argument("focus")
    args = parser.parse_args(argv)
    try:
        result = trace(args.database, args.strategy_id, args.focus)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        result = dict(status="blocked", error=str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "reconciled" else 2


if __name__ == "__main__":
    raise SystemExit(main())
