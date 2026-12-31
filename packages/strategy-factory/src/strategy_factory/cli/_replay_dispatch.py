"""Bind isolated replay results to the dispatch and run tables in one snapshot."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json

from ..application.factory_execution import FactoryExecutionMode, _stable_hash
from ..application.scheduling.dispatch_results import cycle_receipt, COUNT_FIELDS
from ..contracts.evidence import digest, token


def schedule_for(workload, side):
    result = {}
    for row in workload["shards"]:
        key, targets = row.get(side), row.get("target_codes")
        if (
            not token(key)
            or key in result
            or not isinstance(targets, list)
            or not 0 < len(targets) <= 40
            or not all(token(code) for code in targets)
            or len(set(targets)) != len(targets)
        ):
            raise ValueError("invalid_dispatch_schedule")
        result[key] = row
    return result


def _stamp(value):
    if not token(value) or len(value) < 16 or value[10] not in " T" or value[13] != ":":
        raise ValueError("invalid_dispatch_timestamp")
    parsed = datetime.fromisoformat(value)
    return (
        parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    ).astimezone(timezone.utc)


def _references(refs):
    if not isinstance(refs, list):
        raise ValueError("dispatch_artifact_refs")
    result = Counter()
    for ref in refs:
        if not isinstance(ref, dict) or not token(ref.get("artifact_type")):
            raise ValueError("dispatch_artifact_type")
        if ref["artifact_type"] in ("candidate_artifact", "tradeability_certificate"):
            result[
                ref["artifact_type"],
                ref.get("artifact_version"),
                ref.get("payload_hash"),
            ] += 1
    return result


def _receipt(dispatch, run, targets, unique):
    meta = json.loads(dispatch["metadata"], object_pairs_hook=unique)
    summary = json.loads(run["summary"], object_pairs_hook=unique)
    job, rid = dispatch["dispatch_id"], dispatch["run_id"]
    if not isinstance(meta, dict) or not isinstance(summary, dict):
        raise ValueError("dispatch_payload")
    if (
        dispatch["status"] != "success"
        or dispatch["error"]
        or run["error"]
        or not token(run["engine_version"])
        or run["execution_mode"] != dispatch["execution_mode"]
        or run["execution_mode"] not in {mode.value for mode in FactoryExecutionMode}
        or summary.get("dispatch_id") != job
        or meta.get("target_codes") != targets
        or summary.get("requested_target_codes") != targets
        or meta.get("engine_version", run["engine_version"]) != run["engine_version"]
        or meta.get("audit_incomplete")
        or summary.get("audit_incomplete")
        or summary.get("run_status_marker")
        or summary.get("persistence_failure_count")
        or meta.get("run_write_acknowledged") is False
        or meta.get("durable_run_status", run["status"]) != run["status"]
        or not _stamp(dispatch["requested_at"])
        <= _stamp(dispatch["started_at"])
        <= _stamp(dispatch["completed_at"])
    ):
        raise ValueError("dispatch_run_conflict")
    _stamp(run["completed_at"])
    result = dict(
        run_id=rid,
        status=run["status"],
        summary=summary,
        execution_mode=run["execution_mode"],
    )
    fields = cycle_receipt(result, requested=targets)
    if fields["technical_success"] is not True or any(
        name not in meta or digest(meta[name]) != digest(value)
        for name, value in fields.items()
    ):
        raise ValueError("dispatch_receipt_conflict")
    for name in COUNT_FIELDS:
        value = meta.get(name)
        if (
            name in meta
            and name not in fields
            or value is not None
            and (type(value) is not int or value < 0)
        ):
            raise ValueError("dispatch_count_conflict")
    admitted = fields.get("formal_acceptance_count")
    submitted = fields.get("formal_submission_count")
    if admitted is not None and (submitted is None or admitted > submitted):
        raise ValueError("dispatch_count_conflict")
    shard = dict(
        dispatch_id=job,
        run_id=rid,
        target_codes=targets,
        execution_mode=run["execution_mode"],
    )
    receipt = dict(
        fields,
        accepted=True,
        shard_hash=digest(shard),
        engine_version=run["engine_version"],
    )
    refs = json.loads(run["artifact_refs"], object_pairs_hook=unique)
    if digest(refs) != digest(meta.get("artifact_refs")):
        raise ValueError("dispatch_artifact_conflict")
    return shard, receipt, _references(refs)


def read_dispatches(db, rows, days, schedule, run_days, market_day, unique):
    """Only technically acknowledged runs qualify. No business admission is inferred."""
    actual = defaultdict(Counter)
    batches = set()
    for kind in ("candidates", "certificates"):
        for row in rows[kind]:
            value = row["value"]
            rid = value["run_id"]
            if kind == "candidates":
                batches.add((row["day"], rid))
            actual[rid][
                value["artifact_type"],
                value["artifact_version"],
                _stable_hash(value["payload"]),
            ] += 1
    seen, runs = set(), set()
    rows.update(shards=[], receipts=[])
    for dispatch in db.execute("""SELECT dispatch_id,run_id,status,execution_mode,requested_at,started_at,
              completed_at,error,metadata FROM strategy_factory_dispatches ORDER BY dispatch_id"""):
        job, rid = dispatch["dispatch_id"], dispatch["run_id"]
        stored_day = market_day(dispatch["requested_at"], timezone.utc)
        if job not in schedule:
            if (
                stored_day in days
                or rid in actual
                or (run_days is not None and rid in run_days)
            ):
                raise ValueError("unexpected_dispatch_ledger_entry")
            continue
        item = schedule[job]
        day = item["day"]
        if not token(rid) or job in seen or rid in runs:
            raise ValueError("dispatch_run_identity")
        if day != (stored_day if run_days is None else run_days.get(rid)):
            raise ValueError("dispatch_run_day")
        seen.add(job)
        runs.add(rid)
        records = db.execute(
            """SELECT status,engine_version,execution_mode,completed_at,error,summary,
                        artifact_refs FROM strategy_factory_runs WHERE run_id=?""",
            (rid,),
        ).fetchmany(2)
        if len(records) != 1:
            raise ValueError("dispatch_run_missing")
        shard, receipt, refs = _receipt(
            dispatch, records[0], item["target_codes"], unique
        )
        if (day, rid) not in batches or actual[rid] != refs:
            raise ValueError("dispatch_artifact_mismatch")
        for kind, value in (("shards", shard), ("receipts", receipt)):
            rows[kind].append(dict(day=day, key=item["key"], value=value))
    if seen != schedule.keys() or runs != actual.keys():
        raise ValueError("dispatch_coverage_mismatch")


def align_dispatches(ledgers, table, pairs, side):
    aliases = {pair[side]: pair["key"] for pair in pairs}
    normalized = {}
    for row in ledgers["shards"]:
        idx = row["day"], row["key"]
        value = row["value"]
        if idx in table["shards"]:
            native = value["run_id"]
            normalized[idx] = digest(
                dict(value, dispatch_id=row["key"], run_id=aliases.get(native, native))
            )
    table["shards"] = normalized
    for row in ledgers["receipts"]:
        idx = row["day"], row["key"]
        if idx in table["receipts"]:
            table["receipts"][idx] = digest(
                dict(row["value"], shard_hash=normalized[idx])
            )
