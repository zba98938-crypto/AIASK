"""Read one frozen day of factory evidence in a single SQLite snapshot.

A missing observation is never an inferred success. This module measures the
baseline only. Signing an SLO, releasing credentials or resuming dispatch are
outside the measurement process.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timezone
import json
import math
from zoneinfo import ZoneInfo

from ..contracts.evidence import digest, instant, token
from ..contracts.factory_runs import FactoryName, FactoryRunState
from ..domain.trading_calendar import VERIFIED_YEARS, _KNOWN_HOLIDAYS
from .scheduling.dispatch_results import reconcile_receipts

MARKET = ZoneInfo("Asia/Shanghai")
TIERS = ("required", "auxiliary", "incomparable")
FACTORIES = {factory.value for factory in FactoryName}
STATES = {state.value for state in FactoryRunState}


def _list(items):
    if (
        not isinstance(items, list)
        or not all(map(token, items))
        or len(set(items)) != len(items)
    ):
        raise ValueError("invalid_or_duplicate_scope")
    return items


def _day(day):
    if day.year not in VERIFIED_YEARS or day.weekday() > 4 or day in _KNOWN_HOLIDAYS:
        raise ValueError("unverified_market_session")
    return datetime.combine(day, time(15), MARKET).astimezone(timezone.utc)


def _validate(plan, expected_hash, now):
    if digest(plan) != expected_hash:
        raise ValueError("plan_digest_mismatch")
    close = _day(date.fromisoformat(plan["session"]))
    frozen, cutoff = instant(plan["frozen_at"]), instant(plan["cutoff"])
    if not frozen < close <= cutoff <= now:
        raise ValueError("invalid_measurement_window")
    _list(plan["codes"])
    if plan.get("task_key", "run_id") not in ("run_id", "idempotency_key") or plan.get(
        "incidents"
    ):
        raise ValueError("invalid_plan_identity_or_incidents")
    for name in ("tasks", "sources", "batches"):
        if not isinstance(plan[name], dict) or not all(map(token, plan[name])):
            raise ValueError("invalid_plan_map")
    if not set(plan["tasks"].values()) <= FACTORIES:
        raise ValueError("unknown_factory")
    for key, groups in plan["sources"].items():
        if plan["tasks"].get(key) != "market_event_ingest" or set(groups) != set(TIERS):
            raise ValueError("unknown_source_window")
        _list([x for tier in TIERS for x in _list(groups[tier])])
    keys = []
    for batch in plan["batches"].values():
        if not isinstance(batch, dict) or not batch:
            raise ValueError("empty_batch")
        for key, codes in batch.items():
            if not _list(codes):
                raise ValueError("empty_shard")
            keys.append(key)
    _list(keys)
    return close, cutoff


def _percentiles(values):
    ordered = sorted(values)
    return {
        f"p{p}": ordered[math.ceil(len(ordered) * p / 100) - 1] if ordered else None
        for p in (50, 95, 99)
    }


def _rate(n, d):
    return n / d if d else None


def _task(row, owner, now, frozen):
    if row is None:
        return dict(status="missing")
    if row["factory_name"] != owner or row["status"] not in STATES:
        return dict(status="identity_or_status_mismatch")
    try:
        requested = instant(row["requested_at"])
        start = instant(row["started_at"]) if row["started_at"] else None
        end = instant(row["finished_at"]) if row["finished_at"] else None
    except ValueError:
        return dict(status="clock_unknown")
    if (
        requested < frozen
        or (start and start < requested)
        or (end and end < (start or requested))
    ):
        return dict(status="clock_conflict")
    if requested > now:
        return dict(status="future")
    attempts = row["attempt_count"]
    if type(attempts) is not int or attempts < 0:
        return dict(status="invalid_attempts")
    if end and end > now or start and start > now:
        return dict(status="pending_at_cutoff")
    if row["status"] in ("queued", "running"):
        if end or row["status"] == "running" and not start:
            return dict(status="clock_conflict")
        return dict(
            status=row["status"],
            attempts=attempts,
            age_seconds=(now - requested).total_seconds(),
        )
    if (
        not end
        or row["status"] == "succeeded"
        and (not start or not attempts or row["failure_kind"])
    ):
        return dict(status="terminal_evidence_missing")
    return dict(
        status=row["status"],
        attempts=attempts,
        requested_at=requested.isoformat(),
        started_at=start.isoformat() if start else None,
        finished_at=end.isoformat(),
        elapsed_seconds=(end - requested).total_seconds(),
        failure_kind=row["failure_kind"],
    )


def _tasks(db, plan, now, cutoff):
    records = {}
    summaries = {}
    grouped = defaultdict(list)
    use_key = plan.get("task_key") == "idempotency_key"
    condition = "factory_name=? AND idempotency_key=?" if use_key else "run_id=?"
    for key, owner in plan["tasks"].items():
        row = db.execute(
            """SELECT run_id,factory_name,status,requested_at,started_at,finished_at,
                           attempt_count,failure_kind,summary_json FROM factory_run_ledger WHERE """
            + condition,
            (owner, key) if use_key else (key,),
        ).fetchone()
        record = _task(row, owner, now, instant(plan["frozen_at"]))
        if row and record["status"] not in ("future", "identity_or_status_mismatch"):
            record["run_id"] = row["run_id"]
        records[key] = record
        grouped[owner].append(record)
        if "finished_at" in record:
            try:
                summary = json.loads(row["summary_json"])
            except (TypeError, ValueError):
                summary = None
            if isinstance(summary, dict):
                summaries[key] = summary
    counts = Counter(r["status"] for r in records.values())
    executed = sum(
        bool(r.get("started_at")) or r["status"] == "running" for r in records.values()
    )
    retries = [max(0, r["attempts"] - 1) for r in records.values() if "attempts" in r]
    return dict(
        planned=len(records),
        counts=dict(counts),
        on_time=sum(
            r["status"] == "succeeded" and instant(r["finished_at"]) <= cutoff
            for r in records.values()
        ),
        execution_rate=_rate(executed, len(records)),
        success_rate=_rate(counts["succeeded"], len(records)),
        retry_count=sum(retries) if retries else None,
        attempts_observed=len(retries),
        queue_depth=counts["running"] + counts["queued"],
        records=records,
        by_factory={
            k: dict(
                planned=len(values),
                elapsed_seconds=_percentiles(
                    r["elapsed_seconds"] for r in values if "elapsed_seconds" in r
                ),
                samples=sum("elapsed_seconds" in r for r in values),
            )
            for k, values in grouped.items()
        },
    ), summaries


def _sources(plan, summaries, records):
    output = {}
    for tier in TIERS:
        rows = []
        for key, groups in plan["sources"].items():
            summary = summaries.get(key, {})
            sources = summary.get("event_source_status")
            for provider in groups[tier]:
                item = sources.get(provider) if isinstance(sources, dict) else None
                if not isinstance(item, dict) or not token(item.get("status")):
                    state = "unknown"
                elif (
                    item["status"]
                    in ("ok", "complete", "available", "success", "healthy")
                    and not any(
                        item.get(k)
                        for k in ("incomplete", "quota_exhausted", "degraded", "error")
                    )
                    and item.get("available") is not False
                ):
                    state = "available"
                else:
                    state = "unavailable"
                rows.append(
                    dict(
                        task_key=key,
                        run_id=records[key].get("run_id"),
                        provider=provider,
                        status=state,
                    )
                )
        counts = Counter(r["status"] for r in rows)
        output[tier] = dict(
            planned=len(rows),
            counts=dict(counts),
            observations=rows,
            available_rate=None
            if tier == "incomparable"
            else _rate(counts["available"], len(rows)),
        )
    return output


def _bar(row, close, cutoff, now):
    try:
        # kline_1d.updated_at defaults to SQLite CURRENT_TIMESTAMP (UTC).
        value = datetime.fromisoformat(row["updated_at"])
        if value.tzinfo is None:
            value = datetime.strptime(row["updated_at"], "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
    except (TypeError, ValueError):
        return "clock_unknown"
    if value > now:
        return "future"
    if value < close:
        return "stale"
    fields = [row[k] for k in ("open", "high", "low", "close", "volume")]
    if (
        not all(type(x) in (int, float) and math.isfinite(x) for x in fields)
        or row["volume"] < 0
        or not 0
        < row["low"]
        <= min(row["open"], row["close"])
        <= max(row["open"], row["close"])
        <= row["high"]
    ):
        return "invalid"
    return "on_time" if value <= cutoff else "late"


def _market(db, plan, close, cutoff, now):
    day = close.astimezone(MARKET).date().isoformat()
    states = {}
    for code in plan["codes"]:
        rows = db.execute(
            """SELECT open,high,low,close,volume,updated_at FROM kline_1d
          WHERE code=? AND time IN (?,?) LIMIT 2""",
            (code, day, day.replace("-", "")),
        ).fetchall()
        states[code] = (
            "missing"
            if not rows
            else "duplicate"
            if len(rows) > 1
            else _bar(rows[0], close, cutoff, now)
        )
    counts = Counter(states.values())
    return dict(
        planned=len(states),
        counts=dict(counts),
        by_code=states,
        timely_rate=_rate(counts["on_time"], len(states)),
        complete_rate=_rate(counts["on_time"] + counts["late"], len(states)),
    )


def _dispatch(db, plan, now):
    receipts = {}
    owners = defaultdict(set)
    excluded = {}
    plan_hash = digest(plan)
    for batch_id, batch in plan["batches"].items():
        for key in batch:
            row = db.execute(
                "SELECT dispatch_id,run_id,status,requested_at,completed_at,metadata FROM strategy_factory_dispatches WHERE dispatch_id=?",
                (key,),
            ).fetchone()
            if not row:
                continue
            try:
                requested = instant(row["requested_at"])
                end = instant(row["completed_at"])
                if not instant(plan["frozen_at"]) <= requested <= end <= now:
                    excluded[key] = "outside_window"
                    continue
                metadata = json.loads(row["metadata"])
                if not isinstance(metadata, dict):
                    raise ValueError("invalid_metadata")
            except (ValueError, TypeError):
                excluded[key] = "unverified_receipt"
                continue
            if token(row["run_id"]):
                owners[row["run_id"]].add(key)
            if not {"plan_digest", "batch_id", "target_codes"} <= metadata.keys():
                excluded[key] = "unbound_receipt"
                continue
            if (
                metadata["plan_digest"] != plan_hash
                or metadata["batch_id"] != batch_id
                or metadata["target_codes"] != batch[key]
                or metadata.get("audit_incomplete")
            ):
                excluded[key] = "dispatch_conflict"
                continue
            receipts[key] = dict(row) | dict(metadata=metadata)
    for keys in owners.values():
        if len(keys) > 1:
            for key in keys:
                excluded[key] = "reused_run_id"

    def reconcile(batch):
        result = reconcile_receipts(
            batch, [receipts[k] for k in batch if k in receipts and k not in excluded]
        )
        result["excluded"] = {k: excluded[k] for k in batch if k in excluded}
        return result

    output = {key: reconcile(batch) for key, batch in plan["batches"].items()}
    daily = {k: v for batch in plan["batches"].values() for k, v in batch.items()}
    return output, reconcile(daily) if daily else None


def _maturity(db, now):
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "strategy_holdout_seals" not in tables:
        return dict(
            due=None,
            backlog=None,
            oldest_seconds=None,
            review_storage="seals_unavailable",
        )
    has_reviews = "holdout_review_events" in tables
    states = Counter()
    waiting = 0
    ages = []
    records = []
    for row in db.execute(
        "SELECT seal_id,planned_end,frozen_at_utc FROM strategy_holdout_seals ORDER BY seal_id"
    ):
        if instant(row["frozen_at_utc"]) > now:
            continue
        end = _day(date.fromisoformat(row["planned_end"]))
        if end > now:
            waiting += 1
            continue
        key = row["seal_id"]
        history = []
        if has_reviews:
            from .oos_review import _read

            seal, events = _read(db, key)
            history = [e for e in events if instant(e["observed_at"]) <= now]
            if any(
                e["candidate_id"] != seal["candidate_id"]
                or e["source_run_id"] != seal["source_run_id"]
                for e in history
            ):
                raise ValueError("review_identity_mismatch")
        last = history[-1] if history else {}
        state = last.get("state", "unreviewed")
        age = (now - end).total_seconds()
        if state == "reviewed":
            if (
                instant(last["observed_at"]) < end
                or last["report"]["status"] != "measured"
            ):
                raise ValueError("invalid_review_completion")
            age = None
        else:
            ages.append(age)
        states[state] += 1
        records.append(
            dict(
                seal_id=key,
                status=state,
                age_seconds=age,
                reason=last.get("reason"),
                attempts=sum(e["state"] == "replaying" for e in history)
                if has_reviews
                else None,
            )
        )
    return dict(
        due=sum(states.values()),
        counts=dict(states),
        backlog=len(ages),
        oldest_seconds=max(ages, default=None),
        records=records,
        awaiting_window=waiting,
        review_storage="present" if has_reviews else "unavailable",
    )


def _recoveries(incidents, records, now):
    observations = []
    if not isinstance(incidents, dict):
        raise ValueError("invalid_incident_log")
    for key, event in incidents.items():
        started = instant(event["event_at"])
        observed = instant(event["observed_at"])
        if (
            key not in records
            or not started <= observed <= now
            or not token(event.get("run_id"))
            or event["run_id"] != records[key].get("run_id")
        ):
            raise ValueError("invalid_incident")
        row = records[key]
        recovered = None
        if row["status"] == "succeeded" and row["attempts"] > 1:
            finished = instant(row["finished_at"])
            if (
                instant(row["requested_at"])
                <= started
                <= observed
                <= instant(row["started_at"])
                <= finished
            ):
                recovered = (finished - started).total_seconds()
        observations.append(
            dict(
                run_id=event["run_id"],
                task_key=key,
                event_at=started.isoformat(),
                observed_at=observed.isoformat(),
                recovery_seconds=recovered,
                age_seconds=(now - started).total_seconds()
                if recovered is None
                else None,
            )
        )
    return dict(
        planned=len(observations),
        records=observations,
        recovery_seconds=_percentiles(
            x["recovery_seconds"]
            for x in observations
            if x["recovery_seconds"] is not None
        ),
    )


def baseline(db, plan, expected_hash, as_of, incidents=None):
    now = instant(as_of)
    close, cutoff = _validate(plan, expected_hash, now)
    tasks, summaries = _tasks(db, plan, now, cutoff)
    batches, daily = _dispatch(db, plan, now)
    return dict(
        session=plan["session"],
        as_of=now.isoformat(),
        cutoff=cutoff.isoformat(),
        plan_digest=expected_hash,
        approval="pending_approval",
        threshold=None,
        escalation_seconds=None,
        compliant=None,
        tasks=tasks,
        sources=_sources(plan, summaries, tasks["records"]),
        market=_market(db, plan, close, cutoff, now),
        batches=batches,
        daily_dispatch=daily,
        maturity=_maturity(db, now),
        recovery=_recoveries(
            incidents if incidents is not None else {}, tasks["records"], now
        ),
        owners=dict(
            tasks="release_sre",
            sources="market_event_ingest",
            market="market_data",
            batches="strategy_factory",
            maturity="strategy_factory",
            recovery="release_sre",
        ),
    )
