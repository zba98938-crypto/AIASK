"""Report actual target backtests and new formal admissions separately from intake."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any


def count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def identity(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def codes(value: Any) -> list[str]:
    return list(dict.fromkeys(
        token for entry in value if (token := identity(entry))
    )) if isinstance(value, (tuple, list)) else []


def target_coverage(requested: list[str], candidates: list[dict]) -> dict:
    """Only successful target-layer measurements count. Never count a benchmark, plan or preview."""
    measured: set[str] = set()
    failures: dict[str, list[str]] = {}
    for candidate in candidates:
        result = candidate.get("backtest_outcome") or {}
        successful = set(codes(result.get("successful_codes")))
        targets = set(codes(result.get("target_codes")))
        layer = (result.get("layers") or {}).get("target") or {}
        if "successful_codes" in layer:
            successful = set(codes(layer["successful_codes"]))
            targets = targets or set(codes(layer.get("requested_codes")))
        measured.update(successful & targets)
        for key in ("failed_codes", "skipped_codes"):
            for entry in result.get(key) or []:
                if not isinstance(entry, Mapping) or entry.get("layer") == "representative":
                    continue
                code = identity(entry.get("code"))
                if code and (code in targets or entry.get("layer") == "target"):
                    failures.setdefault(code, []).append(identity(entry.get("reason")) or key)
    missing = [code for code in requested if code not in measured]
    return {
        "requested_target_codes": requested,
        "covered_target_codes": [code for code in requested if code in measured],
        "missing_target_codes": missing,
        "coverage_complete": not missing if requested else None,
        "target_code_reasons": {
            code: list(dict.fromkeys(failures.get(code) or ["no_target_backtest" if candidates else "no_candidates"]))
            for code in missing
        },
    }


def _formal_admission(row: Mapping, run_id: str, tested: set[str]) -> bool:
    """'submitted' denotes a separate strategy status. A formal admission reaches 'incubating'."""
    if any(row.get(flag) for flag in ("read_only", "record_only", "diagnostic_only", "refreshed_existing")):
        return False
    if row.get("status") != "incubating" or row.get("submission_lane") != "formal_incubation":
        return False
    if row.get("factory_run_id") != run_id or identity(row.get("tested_object_hash")) not in tested:
        return False
    if not identity(row.get("strategy_id")) or not row.get("incubation_account_id"):
        return False
    if row.get("submission_action_completed") is not True or row.get("created_strategy_pool") is not True:
        return False
    steps = row.get("lifecycle_transition_steps") or []
    for required in ("status_transition", "ensure_incubation_account"):
        receipts = [item for item in steps if isinstance(item, Mapping) and item.get("step") == required]
        if len(receipts) != 1 or receipts[0].get("status") != "success" or receipts[0].get("error"):
            return False
        detail = receipts[0].get("detail") or {}
        if isinstance(detail, Mapping) and (
            detail.get("success") is False or detail.get("ok") is False or detail.get("value") is False
            or detail.get("status") in {"failed", "error", "refused"} or detail.get("error")
        ):
            return False
    return True


async def read_admission(db, strategy_id, run_id, payload):
    """Capture the binding before a later pipeline task replaces its source run."""
    reader = getattr(db, "get_strategy_incubation_account", None)
    account = payload.get("account") if isinstance(payload, Mapping) else None
    account_id = identity(account.get("id")) if isinstance(account, Mapping) else None
    if not callable(reader) or not identity(run_id) or not identity(strategy_id) or not account_id:
        return None
    try:
        row = await reader(strategy_id)
    except Exception:
        return None
    if not isinstance(row, Mapping) or not identity(row.get("source_run_id")):
        return None
    expected = {"strategy_id": strategy_id, "account_id": account_id, "source_run_id": run_id, "status": "active"}
    if any(row.get(key) != value for key, value in expected.items()):
        return {"status": "mismatch"}
    return expected


def _accepted_count(rows, run_id):
    strategies, accounts = set(), set()
    accepted = 0
    for row in rows:
        strategy = row["strategy_id"]
        account = identity(row.get("incubation_account_id"))
        step = next(item for item in row["lifecycle_transition_steps"]
                    if isinstance(item, Mapping) and item.get("step") == "ensure_incubation_account")
        detail = step.get("detail")
        proof = detail.get("admission_readback") if isinstance(detail, Mapping) else None
        if not proof or not account or account in accounts or strategy in strategies:
            return None
        strategies.add(strategy)
        accounts.add(account)
        if proof == {"status": "mismatch"}:
            continue
        if proof != {"strategy_id": strategy, "account_id": account, "source_run_id": run_id, "status": "active"}:
            return None
        accepted += 1
    return accepted if rows else None


def candidate_receipt(run_id: str, requested: list[str], payload: Mapping) -> dict[str, Any]:
    """Use the unabridged evaluation data while it is still available."""
    candidates = payload.get("candidates") or []
    unique = payload.get("unique_candidates") or []
    submissions = payload.get("submit_result") or {}
    rows = [item for item in submissions.get("strategies") or [] if isinstance(item, Mapping)]
    lanes = Counter(item["submission_lane"] for item in rows if item.get("submission_lane"))
    tested = {key for candidate in unique if (key := identity(candidate.get("tested_object_hash")))}
    admissions = [row for row in rows if _formal_admission(row, run_id, tested)]
    summary = (payload.get("backtest_report") or {}).get("summary") or {}
    return {
        **target_coverage(requested, candidates),
        "candidates_spawned": len(candidates),
        "backtest_passed": len(payload.get("backtest_passed_candidates") or []),
        "candidates_after_dedup": len(unique),
        "submitted": count(submissions.get("submitted")),
        "submission_lane_counts": dict(lanes),
        "formal_incubation_count": lanes["formal_incubation"],
        "formal_submission_count": len({row["strategy_id"] for row in admissions}),
        "formal_acceptance_count": _accepted_count(admissions, run_id),
        "observe_incubation_count": lanes["observe_incubation"],
        "submission_failure_count": max(0, len(unique) - len(rows)),
        "shared_result_reused_count": count(summary.get("shared_result_reused_count")),
        "shared_result_group_count": count(summary.get("shared_result_group_count")),
    }


def product_reason(status: str, run_id: str | None, summary: Mapping, requested: list[str] | None = None) -> str | None:
    """No status label, request, plan or aggregate observation can demonstrate an admission."""
    if status != "success":
        return identity(summary.get("skip_reason")) if status == "skipped" and summary.get("skip_reason") else status or "unknown"
    if not identity(run_id):
        return "run_id_missing"
    if summary.get("read_only"):
        return "read_only"
    if summary.get("run_write_acknowledged") is False or summary.get("durable_run_status") not in {None, status}:
        return "run_write_unconfirmed"
    if summary.get("dispatch_write_acknowledged") is False and summary.get("durable_dispatch_status") != "success":
        return "dispatch_write_unconfirmed"
    if summary.get("audit_incomplete") or summary.get("persistence_failure_count"):
        return "evidence_incomplete"
    if summary.get("factory_readiness_can_proceed") is False or summary.get("factory_readiness_blocking_reason_codes"):
        return "readiness_blocked"
    recorded = count(summary.get("recorded_candidate_count"))
    if not recorded or recorded != count(summary.get("candidates_spawned")) or summary.get("candidate_recording_complete") is not True:
        return "candidate_evidence_missing"
    formal = count(summary.get("formal_incubation_count"))
    confirmed = count(summary.get("formal_submission_count"))
    if formal == 0:
        return "no_formal_incubation"
    if not formal or not confirmed or not confirmed <= formal <= recorded:
        return "formal_submission_unconfirmed"
    statuses = summary.get("cycle_stage_statuses") or {}
    if statuses.get("backtest") != "completed" or statuses.get("submit") != "completed":
        return "stage_evidence_missing"
    if summary.get("submission_failure_count"):
        return "submission_incomplete"
    expected = codes(requested) if requested is not None else codes(summary.get("requested_target_codes"))
    if expected and (
        summary.get("coverage_complete") is not True or summary.get("missing_target_codes")
        or expected != codes(summary.get("requested_target_codes"))
        or expected != codes(summary.get("covered_target_codes"))
    ):
        return "target_coverage_incomplete"
    return None
