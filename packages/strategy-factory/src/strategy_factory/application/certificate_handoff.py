"""Bind candidate evidence at the cycle boundary, before publishing a certificate."""

from __future__ import annotations

import sqlite3

from ..contracts.evidence import FactoryEvidence, FactoryIdentity, identity_view
from .tradeability_gate import _canonical_hash


async def bind_cycle_evidence(
    db, candidate, snapshot, certificate, *, run_id, read_only, failures
):
    legs = {
        key: candidate.get(f"tradeability_{key}_evidence")
        for key in ("backtest", "paper")
    }
    legs = {k: v for k, v in legs.items() if isinstance(v, dict) and v}
    view = identity_view(
        candidate,
        candidate.get("research_task"),
        snapshot,
        {
            "run_id": run_id,
            "strategy_version_id": certificate.get("tested_object_hash"),
            "execution_version": candidate.get("execution_version") or candidate.get("execution_contract_hash")
            or certificate.get("execution_contract_hash"),
        },
    )
    certificate["identity"] = identity_view({"identity": view}, *legs.values())
    receipts = {}
    for key, raw in legs.items():
        reason = None
        if (
            certificate["identity"]["status"] == "blocked"
            or certificate["status"] == "blocked"
        ):
            reason = "binding_conflict"
        elif (
            view["status"] != "bound"
            or not all(
                snapshot.get(k)
                for k in (
                    "as_of",
                    "exchange",
                    "timezone_name",
                    "sessions",
                    "calendar_version",
                )
            )
            or not certificate["data_snapshot"].get("snapshot_hash")
            or not all(
                raw.get(k)
                for k in (
                    "source_at",
                    "available_at",
                    "observed_at",
                    "evidence_ref",
                    "candidate_id",
                )
            )
        ):
            reason = "binding_incomplete"
        else:
            try:
                evidence = FactoryEvidence.capture(
                    FactoryIdentity(**view["fields"]),
                    source=raw["evidence_ref"],
                    evidence_type=key,
                    payload={
                        "report": raw,
                        "snapshot": certificate["data_snapshot"],
                        "execution_contract_hash": certificate[
                            "execution_contract_hash"
                        ],
                    },
                    **{k: raw[k] for k in ("source_at", "available_at", "observed_at")},
                    **{
                        k: snapshot[k]
                        for k in (
                            "as_of",
                            "exchange",
                            "timezone_name",
                            "sessions",
                            "calendar_version",
                        )
                    },
                )
            except (ValueError, TypeError, OverflowError):
                reason = "invalid_evidence"
        if reason or read_only:
            receipts[key] = dict(
                reported=False,
                error=reason or "read_only",
                retryable=False,
                persistence="skipped",
            )
        else:
            method = getattr(db, "deliver_factory_evidence", None)
            if not callable(method):
                method = getattr(
                    getattr(db, "factory", None), "deliver_factory_evidence", None
                )
            result = None
            try:
                if callable(method):
                    result = await method(
                        evidence,
                        sender="incubation" if key == "paper" else "backtest",
                        receiver="strategy",
                        operation="certificate_" + key,
                    )
            except (OSError, sqlite3.Error, TimeoutError):
                result = dict(
                    reported=False, error="storage_unavailable", retryable=True
                )
            if not isinstance(result, dict) or (
                result.get("reported") is True
                and (
                    result.get("identity") != view["fields"]
                    or result.get("evidence_id") != evidence.evidence_id
                    or result.get("persistence") != "verified"
                    or not result.get("receipt_id")
                )
            ):
                result = dict(
                    reported=False, error="receipt_unverified", retryable=False
                )
            receipts[key] = result
            if result.get("reported") is not True:
                failures.append(
                    dict(
                        operation="deliver_factory_evidence",
                        stage="certificate",
                        error_type="EvidenceWriteError",
                        error=result.get("error") or "receipt_missing",
                    )
                )
    if receipts:
        certificate["evidence_handoffs"] = receipts
        for key, receipt in receipts.items():
            if receipt.get("reported") is not True:
                error = receipt.get("error") or "receipt_missing"
                if error in (
                    "binding_conflict",
                    "invalid_evidence",
                    "handoff_conflict",
                    "invalid_artifact",
                    "receipt_unverified",
                ):
                    certificate["status"] = "blocked"
                elif certificate["status"] not in ("blocked", "expired", "rejected"):
                    certificate["status"] = "pending_evidence"
                certificate["reason_codes"].append(f"{key}_{error}")
    content = {
        key: value
        for key, value in certificate.items()
        if key not in ("certificate_hash", "certificate_id")
    }
    certificate["certificate_hash"] = _canonical_hash(content)
    certificate["certificate_id"] = (
        "tradeability:" + certificate["certificate_hash"][:24]
    )
