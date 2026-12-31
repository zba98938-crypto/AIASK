"""Insert immutable cross-factory receipts using the current run artifact schema."""

from __future__ import annotations

import json
import sqlite3

from ..contracts.evidence import FactoryEvidence, canonical, digest, token


class MemoryEvidenceStore:
    def __init__(self):
        self.records = {}

    async def insert(self, key, record):
        self.records.setdefault(key, canonical(record))

    async def read(self, key):
        return json.loads(self.records[key]) if key in self.records else None


class SQLiteEvidenceStore:
    """Use the factory driver's transaction and read again after commit."""

    def __init__(self, repository):
        self.repository = repository

    async def insert(self, key, record):
        encoded = canonical(record)
        if (
            len(encoded.encode())
            > self.repository._factory_artifact_payload_max_bytes()
        ):
            raise ValueError("artifact_budget_exceeded")
        async with self.repository.acquire() as conn:
            # A nested savepoint cannot acknowledge an uncommitted outer write.
            if conn._transaction_depth:
                raise ValueError("handoff_requires_commit_boundary")
            async with conn.transaction():
                claim = await conn.fetchrow(
                    "INSERT INTO strategy_factory_scheduler_state(state_key,payload_json) VALUES($1,$2) "
                    "ON CONFLICT(state_key) DO NOTHING RETURNING state_key",
                    key,
                    canonical({"receipt_id": record["receipt_id"]}),
                )
                if claim:
                    await conn.execute(
                        "INSERT INTO strategy_factory_run_artifacts "
                        "(run_id,artifact_type,artifact_version,payload_json,payload_hash) VALUES($1,$2,$3,$4,$5)",
                        record["evidence"]["run_id"],
                        key,
                        "1",
                        encoded,
                        digest(record),
                    )

    async def read(self, key):
        async with self.repository.acquire() as conn:
            rows = await conn.fetch(
                "SELECT a.run_id,a.payload_json,a.payload_hash,s.payload_json AS claim,a.artifact_version "
                "FROM strategy_factory_run_artifacts a JOIN strategy_factory_scheduler_state s "
                "ON a.artifact_type=s.state_key WHERE s.state_key=$1 LIMIT 2",
                key,
            )
        if not rows:
            return None
        if len(rows) != 1 or rows[0]["artifact_version"] != "1":
            raise ValueError("duplicate_or_wrong_version")
        data = rows[0]
        run, raw, checksum, claim = (
            data[k] for k in ("run_id", "payload_json", "payload_hash", "claim")
        )
        if not isinstance(raw, str) or not isinstance(claim, str):
            raise ValueError("missing_artifact")
        row = json.loads(raw)
        if (
            not isinstance(row, dict)
            or digest(row) != checksum
            or not isinstance(row.get("evidence"), dict)
            or row.get("handoff_id") != key
            or row.get("evidence", {}).get("run_id") != run
            or json.loads(claim) != {"receipt_id": row.get("receipt_id")}
        ):
            raise ValueError("artifact_mismatch")
        return row


async def deliver(
    store, evidence: FactoryEvidence, *, sender, receiver, operation, attempt=1
):
    """The attempt is transport metadata. A retry cannot change the accepted content."""
    if (
        not all(token(t) for t in (sender, receiver, operation))
        or type(attempt) is not int
        or attempt < 1
    ):
        raise ValueError("invalid_handoff")
    route = dict(
        sender=sender,
        receiver=receiver,
        operation=operation,
        identity=evidence.identity.to_dict(),
    )
    key = ".".join(("factory", "handoff", "v1", digest(route)))
    record = dict(route, handoff_id=key, evidence=evidence.to_dict())
    record["receipt_id"] = digest(record)
    result = dict(
        handoff_id=key,
        receipt_id=record["receipt_id"],
        evidence_id=evidence.evidence_id,
        identity=route["identity"],
        sender=sender,
        receiver=receiver,
        attempt=attempt,
        reported=False,
        retryable=True,
        next_owner=sender,
        decision=operation,
        status="failed",
        persistence="unverified",
    )
    try:
        await store.insert(key, record)
        stored = await store.read(key)
        if stored is None:
            return dict(result, error="readback_missing")
        if canonical(stored) != canonical(record):
            return dict(result, error="handoff_conflict", retryable=False)
    except (OSError, sqlite3.Error, TimeoutError):
        return dict(result, error="storage_unavailable")
    except ValueError:
        return dict(result, error="invalid_artifact", retryable=False)
    return dict(
        result,
        next_owner=receiver,
        reported=True,
        retryable=False,
        status="completed",
        persistence="verified",
        error=None,
    )
