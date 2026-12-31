"""Publish a pre-registered batch to the existing external claim queue."""

import json

from strategy_factory.contracts.release_pause import require_open

from ...contracts.evidence import canonical, instant
from ...domain.targets import _normalize_target_codes
from ..factory_execution import DEFAULT_FACTORY_EXECUTION_MODE
from ..service_baseline import _validate


async def enqueue_batch(db, plan, expected_hash, batch_id, requested_at):
    now = instant(requested_at)
    cutoff = instant(plan["cutoff"])
    _validate(plan, expected_hash, max(cutoff, now))
    if now < instant(plan["frozen_at"]) or now > cutoff:
        raise ValueError("outside_dispatch_window")
    batch = plan["batches"][batch_id]
    seen = set()
    for key, codes in batch.items():
        if (
            len(codes) > 40
            or _normalize_target_codes(codes, limit=40) != codes
            or seen.intersection(codes)
            or key.startswith("factory_dispatch_shadow_")
        ):
            raise ValueError("invalid_dispatch_scope")
        seen.update(codes)
    mode = DEFAULT_FACTORY_EXECUTION_MODE.value
    async with db.acquire() as conn, conn.transaction():
        await require_open(conn)
        for key, codes in batch.items():
            metadata = dict(
                runner="external",
                batch_id=batch_id,
                plan_digest=expected_hash,
                target_codes=codes,
            )
            await conn.execute(
                """INSERT INTO strategy_factory_dispatches
                (dispatch_id, status, execution_mode, requested_at, metadata)
                VALUES ($1, 'queued', $2, $3, $4) ON CONFLICT(dispatch_id) DO NOTHING""",
                key,
                mode,
                now.isoformat(),
                canonical(metadata),
            )
            row = await conn.fetchrow(
                "SELECT execution_mode, metadata FROM strategy_factory_dispatches WHERE dispatch_id=$1",
                key,
            )
            fields = json.loads(row["metadata"]) if row else None
            if (
                not isinstance(fields, dict)
                or row["execution_mode"] != mode
                or any(
                    fields.get(k) != metadata[k]
                    for k in ("batch_id", "plan_digest", "target_codes")
                )
                or fields.get("runner") not in ("external", "standalone")
                or fields.get("audit_incomplete")
            ):
                raise ValueError("dispatch_conflict")
    return list(batch)
