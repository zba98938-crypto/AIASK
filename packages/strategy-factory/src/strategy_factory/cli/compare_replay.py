"""Compare isolated replay exports against the frozen workload. Read only."""

import sqlite3
import argparse
from .upgrade_factory_schema import _read
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

from ..contracts.evidence import digest
from ._replay_dispatch import align_dispatches, read_dispatches, schedule_for

KINDS = ("shards", "candidates", "certificates", "fills", "states", "receipts")


def _identifier(value):
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ValueError("invalid_identity")
    return value


def _index(rows, days):
    if not isinstance(rows, list):
        raise ValueError("invalid_records")
    values = {}
    for row in rows:
        day = row["day"]
        key = (day, _identifier(row["key"]))
        if (
            day not in days
            or not isinstance(row["value"], dict)
            or not row["value"]
            or set(row) != {"day", "key", "value"}
        ):
            raise ValueError("invalid_record")
        checksum = digest(row["value"])
        if values.setdefault(key, checksum) != checksum:
            raise ValueError("conflicting_retry")
    return values


def _ledger(run, days, table, missing):
    ledger = run.get("ledger_keys")
    if not isinstance(ledger, dict) or set(ledger) != set(days):
        raise ValueError("incomplete_ledger_calendar")
    for day in days:
        entries = ledger[day]
        if not isinstance(entries, dict) or set(entries) != set(KINDS[1:-1]):
            raise ValueError("incomplete_ledger")
        for kind, keys in entries.items():
            if not isinstance(keys, list) or len({_identifier(k) for k in keys}) != len(
                keys
            ):
                raise ValueError("invalid_ledger_keys")
            actual = {k for d, k in table[kind] if day == d}
            if actual - set(keys):
                raise ValueError("unexpected_export_key")
            for key in sorted(set(keys) - actual):
                missing.append(dict(side=run["side"], kind=kind, day=day, key=key))


_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _market_day(stamp, naive_zone):
    if len(stamp) < 16 or stamp[10] not in ("T", " "):
        raise ValueError("invalid_ledger_timestamp")
    instant = datetime.fromisoformat(stamp)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=naive_zone)
    return instant.astimezone(_SHANGHAI).date().isoformat()


_TRADE_LINKS = ("strategy_id", "signal_id", "position_id", "source_order_id")


def _check_orders(db, names, columns, fills, first_day, trade_zone):
    """Validate touched orders through the last replay session, including prior fills."""
    if not fills:
        return
    full = set(_TRADE_LINKS) <= columns
    if "paper_orders" not in names or "source_order_id" not in columns:
        if full:
            raise ValueError("missing_replay_orders")
        return
    available = {
        r["name"].lower() for r in db.execute("PRAGMA table_info(paper_orders)")
    }
    shared = [k for k in _TRADE_LINKS[:-1] if k in columns and k in available]
    if full and len(shared) != 3:
        raise ValueError("missing_replay_order_links")
    projection = ",".join(["id", "account_id", "code", "direction", "shares", *shared])
    orders = {}
    totals = {}

    def apply_trade(trade):
        key = _identifier(trade["source_order_id"])
        if key not in orders:
            matches = db.execute(
                f"SELECT {projection} FROM paper_orders WHERE id=?", (key,)
            ).fetchmany(2)
            if len(matches) != 1 or str(matches[0]["id"]) != key:
                raise ValueError("replay_order_identity")
            orders[key] = matches[0]
        order = orders[key]
        qty = trade["quantity"]
        if (
            order["account_id"] != trade["account_id"]
            or order["code"] != trade["stock_code"]
            or order["direction"] != trade["trade_type"]
            or order["direction"] not in ("buy", "sell")
            or any(order[k] != trade[k] for k in shared)
            or type(qty) is not int
            or qty <= 0
            or type(order["shares"]) is not int
        ):
            raise ValueError("replay_order_binding")
        totals[key] = totals.get(key, 0) + qty
        if totals[key] > order["shares"]:
            raise ValueError("replay_order_overfill")

    for row in fills:
        apply_trade(row["value"])

    # Restrict the prior history to touched orders in one query. Parse time
    # with the same rules as the export, never by lexical timestamp order.
    fields = ",".join(
        [
            "trade_time",
            "source_order_id",
            "account_id",
            "stock_code",
            "trade_type",
            "quantity",
            *shared,
        ]
    )
    history = db.execute(
        f"SELECT {fields} FROM paper_trades WHERE source_order_id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(orders)),),
    )
    for trade in history:
        if _market_day(trade["trade_time"], trade_zone) < first_day:
            apply_trade(trade)


def _check_receipts(db, names, columns, fills, days, trade_zone):
    """Require a one-to-one match even when an entire trade export is empty."""
    from ..application.paper_reconciliation import audit_fills

    if not set(_TRADE_LINKS) <= columns:
        return
    if "strategy_trade_position_fills" not in names:
        if fills:
            raise ValueError("missing_replay_fill_ledger")
        return
    trades = [dict(row["value"], id=row["key"]) for row in fills]
    receipts = [
        dict(row)
        for row in db.execute(
            "SELECT fill_id,position_id,trade_id,order_id,signal_id,strategy_id,"
            "account_id,code,fill_side,quantity,price,amount,commission,trade_time "
            "FROM strategy_trade_position_fills"
        )
        if _market_day(_identifier(row["trade_time"]), trade_zone) in days
    ]
    audit_fills(trades, receipts)


def read_ledgers(
    path, days, *, fill_timezone="Asia/Shanghai", run_days=None, dispatch_schedule=None
):
    """Project native records from one read transaction per isolated copy."""
    rows = {kind: [] for kind in KINDS[1:-1]}
    if fill_timezone not in ("Asia/Shanghai", "UTC"):
        raise ValueError("invalid_fill_timezone")
    trade_zone = _SHANGHAI if fill_timezone == "Asia/Shanghai" else timezone.utc
    first_day, last_day = min(days), max(days)
    with _read(path) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        db.row_factory = sqlite3.Row
        names = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if (
            not {
                "paper_trades",
                "strategy_status_events",
                "strategy_factory_run_artifacts",
            }
            <= names
        ):
            raise ValueError("missing_replay_ledger")
        # Older snapshots may predate one or more trade links. Preserve NULL
        # separately from an absent column, and never project arbitrary metadata.
        available = {
            row["name"].lower() for row in db.execute("PRAGMA table_info(paper_trades)")
        }
        links = "".join(
            f',"{name}" AS "{name}"' for name in _TRADE_LINKS if name in available
        )
        queries = {
            "fills": (
                "SELECT id,trade_time,account_id,stock_code,trade_type,price,quantity,amount,commission"
                f"{links} FROM paper_trades ORDER BY trade_time,id"
            ),
            "states": "SELECT id,strategy_id,from_status,to_status,event_type,created_at,metadata FROM strategy_status_events ORDER BY created_at,id",
            "artifacts": "SELECT run_id,artifact_type,artifact_version,payload_json,payload_hash,created_at FROM strategy_factory_run_artifacts WHERE artifact_type IN ('candidate_artifact','tradeability_certificate') ORDER BY created_at,id",
        }
        for source, sql in queries.items():
            for row in db.execute(sql):
                value = dict(row)
                stamp = _identifier(
                    value["trade_time" if source == "fills" else "created_at"]
                )
                day = _market_day(
                    stamp, trade_zone if source == "fills" else timezone.utc
                )
                if run_days is not None and source != "fills":
                    if source == "states":
                        metadata = json.loads(
                            value["metadata"], object_pairs_hook=_unique
                        )
                        if not isinstance(metadata, dict):
                            raise ValueError("invalid_state_metadata")
                        native = metadata.get("factory_run_id")
                    else:
                        native = value["run_id"]
                    if native in run_days:
                        day = run_days[native]
                    elif day in days:
                        raise ValueError("unmapped_historical_record")
                if day not in days:
                    if source == "fills" and first_day < day < last_day:
                        raise ValueError("off_schedule_fill")
                    continue
                kind = source
                if source == "artifacts":
                    from ..application.factory_execution import _stable_hash

                    payload = json.loads(
                        value.pop("payload_json"), object_pairs_hook=_unique
                    )
                    if (
                        not isinstance(payload, dict)
                        or not payload
                        or _stable_hash(payload) != value.pop("payload_hash")
                    ):
                        raise ValueError("invalid_artifact_payload")
                    value["payload"] = payload
                    key = _identifier(value["run_id"])
                    if value["artifact_type"] == "candidate_artifact":
                        kind = "candidates"
                    else:
                        kind = "certificates"
                        key = json.dumps(
                            [key, _identifier(payload["certificate_id"])],
                            separators=(",", ":"),
                            ensure_ascii=False,
                        )
                elif source == "states":
                    key = str(value.pop("id"))
                    value["metadata"] = json.loads(
                        value["metadata"], object_pairs_hook=_unique
                    )
                else:
                    key = _identifier(value.pop("id"))
                rows[kind].append(dict(day=day, key=key, value=value))
        _check_orders(db, names, available, rows["fills"], first_day, trade_zone)
        _check_receipts(db, names, available, rows["fills"], days, trade_zone)
        if dispatch_schedule is not None:
            if not {"strategy_factory_runs", "strategy_factory_dispatches"} <= names:
                raise ValueError("missing_dispatch_ledger")
            read_dispatches(
                db, rows, days, dispatch_schedule, run_days, _market_day, _unique
            )
    for records in rows.values():
        if len(_index(records, days)) != len(records):
            raise ValueError("duplicate_ledger_record")
    return rows


def paper_fills(path, days):
    return read_ledgers(path, days)["fills"]


def candidate_index(ledgers):

    result = {}
    identities = set()
    for row in ledgers["candidates"]:
        run = row["value"]["run_id"]
        payload = row["value"]["payload"]
        items = payload.get("candidate_manifest")
        if items is None and isinstance(payload.get("candidates"), list):
            items = [
                dict(
                    candidate_id=c.get("candidate_id") or c.get("id"),
                    content_hash=digest(c),
                )
                for c in payload["candidates"]
                if isinstance(c, dict)
            ]
            if len(items) != len(payload["candidates"]):
                raise ValueError("invalid_candidate")
        if not isinstance(items, list):
            raise ValueError("incomplete_candidate_manifest")
        count = payload.get("candidate_count", len(items))
        if type(count) is not int or count != len(items):
            raise ValueError("candidate_count_mismatch")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("invalid_candidate")
            cid = _identifier(item.get("candidate_id"))
            if (run, cid) in identities:
                raise ValueError("duplicate_candidate")
            identities.add((run, cid))
            key = json.dumps([run, cid], ensure_ascii=False, separators=(",", ":"))
            result[row["day"], key] = _identifier(item.get("content_hash"))
    for row in ledgers["certificates"]:
        value = row["value"]
        if (
            value["run_id"],
            _identifier(value["payload"].get("candidate_id")),
        ) not in identities:
            raise ValueError("orphan_certificate")
    return result


def _align_runs(pairs, side, ledgers, table, days):
    """Align only after checking native keys and values against the copy."""
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("invalid_run_pairs")
    aliases = {}
    logical = set()
    for pair in pairs:
        if not isinstance(pair, dict) or set(pair) != {"day", "key", "old", "new"}:
            raise ValueError("invalid_run_pair")
        day = pair["day"]
        native = _identifier(pair[side])
        key = _identifier(pair["key"])
        if day not in days or native in aliases or (day, key) in logical:
            raise ValueError("ambiguous_run_pair")
        aliases[native] = (day, key)
        logical.add((day, key))
    batches = {(r["day"], r["value"]["run_id"]) for r in ledgers["candidates"]}
    if batches != {(d, n) for n, (d, _) in aliases.items()}:
        raise ValueError("run_pair_coverage")
    for kind in ("candidates", "certificates"):
        aligned = {}
        for row in ledgers[kind]:
            if (row["day"], row["key"]) not in table[kind]:
                continue
            value = row["value"]
            day, key = aliases[value["run_id"]]
            if day != row["day"]:
                raise ValueError("run_day_mismatch")
            normalized = dict(value, run_id=key)
            if kind == "certificates":
                key = json.dumps(
                    [key, value["payload"]["certificate_id"]],
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            aligned[day, key] = digest(normalized)
        table[kind] = aligned
    objects = {}
    for (day, encoded), checksum in table["candidate_objects"].items():
        native, cid = json.loads(encoded)
        objects[
            day,
            json.dumps(
                [aliases[native][1], cid], ensure_ascii=False, separators=(",", ":")
            ),
        ] = checksum
    table["candidate_objects"] = objects


def _validate_sessions(days):
    from ..domain.trading_calendar import VERIFIED_YEARS, get_trading_calendar

    first, last = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    if not set(range(first.year, last.year + 1)) <= VERIFIED_YEARS:
        raise ValueError("unverified_calendar_year")
    calendar = get_trading_calendar()
    expected = []
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        if day.weekday() < 5 and calendar.is_trading_day(day):
            expected.append(day.isoformat())
    if set(days) - set(expected):
        raise ValueError("closed_market_day")
    if days != expected:
        raise ValueError("missing_market_day")


def _validate_scope(plan, workload):
    if plan["mode"] != "isolated_replay" or plan["business_eligible"] is not False:
        raise ValueError("not_isolated")
    left, right = (plan["copies"][k] for k in ("old", "new"))
    if left["sha256"] != right["sha256"] or Path(left["path"]).samefile(right["path"]):
        raise ValueError("invalid_copies")
    days = workload["days"]
    if (
        not days
        or days != sorted(set(days))
        or any(date.fromisoformat(d).isoformat() != d for d in days)
    ):
        raise ValueError("invalid_days")
    _validate_sessions(days)
    historical = workload.get("historical_replay", False)
    if type(historical) is not bool:
        raise ValueError("invalid_historical_mode")
    if historical:
        pairs = workload.get("run_pairs")
        if (
            not isinstance(pairs, list)
            or not pairs
            or any(
                not isinstance(pair, dict) or set(pair) != {"old", "new", "day", "key"}
                for pair in pairs
            )
            or {pair["day"] for pair in pairs} != set(days)
        ):
            raise ValueError("historical_run_pairs")
    expected = {(r["day"], _identifier(r["key"])) for r in workload["shards"]}
    if len(expected) != len(workload["shards"]) or {k[0] for k in expected} != set(
        days
    ):
        raise ValueError("invalid_shard_schedule")
    for side in ("old", "new"):
        schedule_for(workload, side)
    return days, historical, expected


def _source(plan, workload, side):
    return read_ledgers(
        Path(plan["copies"][side]["path"]),
        set(workload["days"]),
        run_days={
            _identifier(pair[side]): pair["day"] for pair in workload["run_pairs"]
        }
        if workload.get("historical_replay")
        else None,
        fill_timezone=workload.get("fill_timezone", "Asia/Shanghai"),
        dispatch_schedule=schedule_for(workload, side),
    )


def compare(plan, workload, old, new, explanations=None):
    days, historical, expected = _validate_scope(plan, workload)
    pairs = workload.get("run_pairs", [])
    if _identifier(old["version"]) == _identifier(new["version"]):
        raise ValueError("same_version")
    scope = digest(
        dict(
            plan=plan,
            workload=workload,
            ledgers=[old.get("ledger_keys"), new.get("ledger_keys")],
            versions=[old["version"], new["version"]],
        )
    )
    missing = []
    tables = []
    counts = {}
    incomplete_links = {}
    for side, run in [("old", old), ("new", new)]:
        if (
            run["side"] != side
            or run["plan_hash"] != digest(plan)
            or run["workload_hash"] != digest(workload)
            or run["business_eligible"] is not False
        ):
            raise ValueError("run_scope_mismatch")
        table = {k: _index(run["records"][k], days) for k in KINDS}
        _ledger(run, days, table, missing)
        for kind in ("shards", "receipts"):
            if table[kind].keys() - expected:
                raise ValueError("unexpected_shard")
        for receipt in run["records"]["receipts"]:
            key = (receipt["day"], receipt["key"])
            value = receipt["value"]
            if (
                value.get("accepted") is not True
                or key not in table["shards"]
                or value.get("shard_hash") != table["shards"][key]
            ):
                raise ValueError("unconfirmed_shard")
        ledgers = _source(plan, workload, side)
        incomplete_links[side] = [
            dict(day=row["day"], key=row["key"])
            for row in ledgers["fills"]
            if any(row["value"].get(k) in (None, "") for k in _TRADE_LINKS)
        ]
        for kind, records in ledgers.items():
            source = _index(records, days)
            if table[kind].keys() - source.keys():
                raise ValueError("unbacked_" + kind)
            for (day, key), checksum in source.items():
                if (day, key) not in table[kind]:
                    gap = dict(side=side, kind=kind, day=day, key=key)
                    if gap not in missing:
                        missing.append(gap)
                elif table[kind][day, key] != checksum:
                    if kind in ("shards", "receipts"):
                        raise ValueError("dispatch_ledger_mismatch")
                    raise ValueError(
                        "paper_fill_mismatch"
                        if kind == "fills"
                        else "ledger_value_mismatch"
                    )
        table["candidate_objects"] = candidate_index(ledgers)
        if "run_pairs" in workload:
            _align_runs(workload["run_pairs"], side, ledgers, table, days)
        align_dispatches(ledgers, table, pairs, side)
        if historical:
            logical = {pair[side]: pair["key"] for pair in pairs}
            for row in ledgers["states"]:
                idx = (row["day"], row["key"])
                if idx in table["states"]:
                    value = row["value"]
                    metadata = value["metadata"]
                    normalized = dict(
                        metadata, factory_run_id=logical[metadata["factory_run_id"]]
                    )
                    table["states"][idx] = digest(dict(value, metadata=normalized))
        tables.append(table)
        counts[side] = {k: len(v) for k, v in table.items()}
    notes = {} if explanations is None else dict(explanations)
    changes = []
    for kind in (*KINDS, "candidate_objects"):
        a, b = (t[kind] for t in tables)
        for key in sorted(a.keys() | b.keys()):
            if a.get(key) == b.get(key):
                continue
            item = dict(
                kind=kind, day=key[0], key=key[1], old=a.get(key), new=b.get(key)
            )
            ref = digest([scope, item])
            reason = notes.pop(ref, None)
            changes.append(
                dict(
                    item,
                    ref=ref,
                    reason=_identifier(reason) if reason is not None else None,
                )
            )
    if notes:
        raise ValueError("stale_explanation")
    return dict(
        scope=scope,
        counts=counts,
        incomplete_trade_links=incomplete_links,
        missing=missing,
        changes=changes,
        reconciled=not missing and all(c["reason"] for c in changes),
        business_eligible=False,
        business_accepted=0,
    )


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate_key")
    return obj


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("plan", "workload", "old", "new"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--explanations", type=Path)
    try:
        report = compare(
            **{
                k: json.loads(v.read_bytes(), object_pairs_hook=_unique)
                for k, v in vars(parser.parse_args(argv)).items()
                if v is not None
            }
        )
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError) as exc:
        print(json.dumps(dict(status="blocked", error=type(exc).__name__)))
        return 1
    print(json.dumps(report, sort_keys=True, ensure_ascii=False))
    return 0 if report["reconciled"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
