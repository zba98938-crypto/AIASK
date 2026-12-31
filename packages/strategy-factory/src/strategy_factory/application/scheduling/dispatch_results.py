"""Dispatch terminal state, cycle evidence and batch coverage are independent."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from ..cycle.production import codes, count, identity, product_reason
from ..factory_execution import is_shadow_readonly
from ...contracts.dispatch_receipt import COUNT_FIELDS, RECEIPT_FIELDS
from ...contracts.stage import normalize_run_status


def cycle_receipt(
    result: Mapping[str, Any], *, requested: list[str] | None = None, diagnostics: Mapping | None = None,
) -> dict:
    summary = result.get("summary") or {}
    fields = {key: summary[key] for key in (*RECEIPT_FIELDS, *COUNT_FIELDS) if key in summary}
    fields.update(diagnostics or {})
    if is_shadow_readonly(result.get("execution_mode")) or (result.get("run_header") or {}).get("read_only"):
        fields["read_only"] = True
    raw = str(result.get("status") or "").strip().lower()
    reason = product_reason(raw, result.get("run_id"), fields, requested)
    if not reason and (result.get("error") or summary.get("error") or result.get("degraded")):
        reason = "cycle_error"
    if not reason and (summary.get("product_success") is False or result.get("product_success") is False):
        reason = summary.get("product_reason") or "product_not_confirmed"
    fields.update(
        result_status=result.get("status"), technical_success=normalize_run_status(raw).value.startswith("success"),
        product_success=not reason, product_reason=reason,
    )
    return fields


def dispatch_terminal(
    key: str, result: Mapping, requested: list[str], diagnostics: Mapping | None = None,
) -> dict:
    run_id = identity(result.get("run_id"))
    raw = result.get("status")
    status = normalize_run_status(raw).value.split("_", 1)[0]
    fields = cycle_receipt(result, requested=requested, diagnostics=diagnostics)
    expected = (result.get("summary") or {}).get("dispatch_id")
    if expected and expected != key:
        status, run_id = "failed", None
        fields = {"result_status": raw, "product_success": False, "product_reason": "dispatch_id_mismatch"}
    fields.update(
        parity_status=(result.get("parity_result") or {}).get("status"),
        artifact_refs=list(result.get("artifact_refs") or []),
        degraded=status == "partial", technical_success=status == "success",
    )
    reason = fields.get("product_reason")
    message = f"Strategy Factory dispatch {key} run_id={run_id} result_status={raw} product_success={fields['product_success']}"
    if reason:
        message += f" reason={reason}"
    return {
        "status": status, "message": message, "run_id": run_id, "fields": fields,
        "error": (result.get("error") or (result.get("summary") or {}).get("error") or reason) if status == "failed" else None,
    }


def _shard(receipt: Mapping, requested: list[str], index: int) -> dict:
    status = str(receipt.get("status") or "unknown").lower()
    meta = receipt.get("metadata") if isinstance(receipt.get("metadata"), Mapping) else {}
    run_id = identity(receipt.get("run_id"))
    dispatch_id = identity(receipt.get("dispatch_id"))
    raw = identity(meta.get("result_status"))
    reported = raw or status
    reason = product_reason(reported, run_id, meta, requested)
    if not dispatch_id:
        reason = "dispatch_id_missing"
    elif status != "success":
        reason = reason or status
    elif not raw:
        reason = "cycle_result_missing"
    elif meta.get("product_success") is not True:
        reason = meta.get("product_reason") or reason or "product_not_confirmed"
    expected = codes(requested)
    covered = codes(meta.get("covered_target_codes"))
    actual = [code for code in expected if code in covered and run_id and dispatch_id]
    missing = [code for code in expected if code not in actual]
    unmeasured = meta.get("target_code_reasons") or {}
    return {
        "shard_index": index, "dispatch_id": dispatch_id, "run_id": run_id, "dispatch_status": status,
        "result_status": raw, "technical_success": status == "success", "product_success": not reason,
        "product_reason": reason, "requested_target_codes": expected, "covered_target_codes": actual,
        "missing_target_codes": missing,
        "target_code_reasons": {
            code: unmeasured.get(code) or [reason or "coverage_unknown"] for code in missing
        },
        **{field: count(meta.get(field)) for field in COUNT_FIELDS},
    }


def _batch_outcome(shards: list[dict], complete: bool, identities: bool) -> tuple[str, bool, str | None]:
    last = shards[-1]
    statuses = [item["result_status"] or item["dispatch_status"] for item in shards]
    all_done = complete and all(item["technical_success"] for item in shards)
    if not all_done:
        final = last["dispatch_status"]
        if final in {"partial", "skipped", "failed"} and normalize_run_status(statuses[-1]).value.split("_")[0] == final:
            final = statuses[-1]
        return final, False, last["product_reason"] or final
    status = statuses[0] if len(set(statuses)) == 1 else "partial"
    if not identities:
        return status, True, "run_identity_incomplete"
    return status, True, next((item["product_reason"] for item in shards if item["product_reason"]), None)


def _dispatch_slo(planned, shards, *, conflicts=(), unconfirmed=0, omitted=0, extra=0):
    """Measure a batch against its plan. Submission cannot prove downstream acceptance."""
    runs = Counter(row["run_id"] for row in shards if row["run_id"])
    keys = Counter(row["dispatch_id"] for row in shards)
    counts = dict(received=len(shards), technical_success=0, failed=0, observe_only=0,
                  formal_submission=0, identity_conflict=0, unconfirmed=unconfirmed,
                  not_dispatched=omitted, missing_receipt=planned - len(shards) - unconfirmed - omitted)
    verified = unknown = 0
    for row in shards:
        key, run = row["dispatch_id"], row["run_id"]
        if not key or key in conflicts or keys[key] > 1 or runs[run] > 1:
            counts["identity_conflict"] += 1
            continue
        counts["failed"] += int(row["dispatch_status"] == "failed")
        counts["technical_success"] += int(row["technical_success"])
        counts["observe_only"] += int(row["technical_success"] and row["result_status"] == "success_observe_only")
        counts["formal_submission"] += int(row["product_success"])
        if row["product_success"]:
            accepted = row["formal_acceptance_count"]
            submitted = row["formal_submission_count"]
            if accepted is None or accepted > submitted:
                unknown += 1
            elif accepted == submitted:
                verified += 1
    return {
        "window": "batch", "owner": "strategy_factory", "approval": "pending_approval",
        "planned": planned, "counts": counts, "unexpected_receipts": extra,
        "rates": {name: value / planned if planned else None for name, value in counts.items()},
        "verified_acceptance_shards": verified, "acceptance_unknown_shards": unknown,
        "formal_acceptance_rate": (
            verified / planned if planned and not unknown and not extra and not counts["identity_conflict"]
            and not counts["missing_receipt"] and not unconfirmed else None
        ),
    }


def summarize_dispatches(
    chunks: list[list[str]], results: list[dict], *, default_universe: bool, error: Exception | None = None,
) -> dict:
    shards = [_shard(row, chunk, i) for i, (row, chunk) in enumerate(zip(results, chunks), 1)]
    run_ids = codes([item["run_id"] for item in shards])
    dispatch_ids = codes([item["dispatch_id"] for item in shards])
    extra = len(results) > len(chunks)
    identities = not extra and len(run_ids) == len(shards) == len(dispatch_ids)
    issued = [code for chunk in chunks[:len(results)] for code in chunk]
    uncertain = chunks[len(results)] if error and len(results) < len(chunks) else []
    omitted = [code for chunk in chunks[len(results)+int(bool(error)):] for code in chunk]
    requested = codes(issued + uncertain + omitted)
    covered = codes([code for item in shards for code in item["covered_target_codes"]])
    missing = [code for code in requested if code not in covered]
    raw_counts = Counter(item["result_status"] or "unknown" for item in shards)
    if extra or (not shards and not error):
        stop = "unexpected_receipt" if extra else "receipt_missing"
        status, technical, reason = "failed", False, stop
    elif error:
        status, technical, reason, stop = "failed", False, "dispatch_unconfirmed", "dispatch_unconfirmed"
    else:
        status, technical, reason = _batch_outcome(shards, len(results) == len(chunks), identities)
        stop = (shards[-1]["result_status"] or status) if len(results) < len(chunks) else None
    counts = {}
    for key in COUNT_FIELDS:
        values = [item[key] for item in shards]
        counts[key] = sum(values) if shards and identities and None not in values else None
    unknown = int(bool(error) and len(results) < len(chunks))
    summary = {
        "dispatch_slo": _dispatch_slo(len(chunks), shards, unconfirmed=unknown,
                                      omitted=len(chunks) - len(shards) - unknown,
                                      extra=max(0, len(results) - len(chunks))),
        **counts, "product_success": not reason, "product_reason": reason, "technical_success": technical,
        "dispatch_count": len(results), "planned_dispatch_count": len(chunks),
        "not_dispatched_count": max(0, len(chunks) - len(results) - int(bool(error))), "not_dispatched_reason": stop,
        "unconfirmed_target_codes": uncertain, "unconfirmed_dispatch_count": unknown,
        "stopped_after_dispatch_id": shards[-1]["dispatch_id"] if stop and shards else None,
        "default_universe_dispatch": default_universe,
        "default_universe_code_count": len(requested) if default_universe else 0,
        "run_identity_complete": identities, "result_status_counts": dict(raw_counts),
        "requested_target_codes": requested, "dispatched_target_codes": issued,
        "not_dispatched_target_codes": omitted, "covered_target_codes": covered, "missing_target_codes": missing,
        "coverage_complete": (not missing and identities and not stop) if requested else None,
        "target_code_reasons": {
            **{code: reasons for shard in shards for code, reasons in shard["target_code_reasons"].items()},
            **{code: ["not_dispatched", stop] for code in omitted},
            **{code: ["dispatch_unconfirmed"] for code in uncertain},
        },
        "shards": shards,
    }
    return {
        "status": status, "run_ids": run_ids, "dispatches": results, "summary": summary,
        **({"error": str(error), "error_type": type(error).__name__} if error else {}),
        "technical_success": technical, "product_success": not reason, "product_reason": reason,
        "run_id": run_ids[0] if len(shards) == len(run_ids) == 1 else None,
    }


def reconcile_receipts(plan: Mapping[str, list[str]], receipts: list[dict]) -> dict:
    """Reconcile persisted receipts by frozen dispatch ID, independent of arrival order."""
    if not plan or any(not identity(key) or not scope or codes(scope) != scope for key, scope in plan.items()):
        raise ValueError("invalid_dispatch_plan")
    seen, conflicts, unexpected = {}, set(), set()
    owners = {}
    malformed = set()
    for row in receipts:
        key = identity(row.get("dispatch_id"))
        if key not in plan:
            unexpected.add(key or "<missing>")
            continue
        shard = _shard(row, plan[key], 0)
        run = shard["run_id"]
        if run and owners.setdefault(run, key) != key:
            conflicts.update((key, owners[run]))
        # Only a missing count may be filled. A contradictory or malformed
        # acknowledgement invalidates the shard in every arrival order.
        previous = seen.setdefault(key, shard)
        field = "formal_acceptance_count"
        metadata = row.get("metadata")
        if isinstance(metadata, Mapping) and metadata.get(field) is not None and shard[field] is None:
            malformed.add(key)
        if previous != shard:
            if (previous | {field: None}) != (shard | {field: None}):
                conflicts.add(key)
            elif previous[field] is None:
                seen[key] = shard
            elif shard[field] is not None:
                conflicts.add(key)
    conflicts.update(key for key in malformed if seen[key]["formal_acceptance_count"] is not None)
    missing = sorted(set(plan) - seen.keys())
    confirmed = {k: v["formal_submission_count"] for k, v in seen.items()
                 if k not in conflicts and v["product_success"]}
    accepted = {key: n for key, n in confirmed.items() if seen[key]["formal_acceptance_count"] == n}
    gaps = sorted(set(plan) - accepted.keys())
    return {
        "accepted_by_dispatch": accepted,
        "acceptance_gap_dispatch_ids": gaps,
        "acceptance_complete": not gaps and not unexpected,
        "dispatch_slo": _dispatch_slo(len(plan), list(seen.values()), conflicts=conflicts, extra=len(unexpected)),
        "complete": len(confirmed) == len(plan) and not unexpected,
        "confirmed_formal_count": sum(confirmed.values()),
        "confirmed_by_dispatch": confirmed,
        "missing_dispatch_ids": missing,
        "conflicting_dispatch_ids": sorted(conflicts),
        "unexpected_dispatch_ids": sorted(unexpected),
        "unconfirmed_dispatch_ids": sorted(seen.keys() - confirmed.keys()),
    }
