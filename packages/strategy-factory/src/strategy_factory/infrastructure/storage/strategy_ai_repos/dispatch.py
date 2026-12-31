from __future__ import annotations

import logging
from typing import List, Optional

from aiask_quant_core.storage.sqlite.strategy_factory_json_budget import (
    bounded_json_text,
    strategy_json_field_max_bytes,
)

from strategy_factory.contracts.release_pause import require_open

logger = logging.getLogger(__name__)


class _DispatchMixin:
    def _decode_factory_dispatch(self, row: dict) -> dict:
        result = dict(row)
        result["metadata"] = self._decode_json_field(result.get("metadata"), {})
        return result

    async def create_strategy_factory_dispatch(self, payload: dict) -> dict:
        data = dict(payload or {})
        dispatch_id = str(data.get("dispatch_id") or "").strip()
        if not dispatch_id:
            raise ValueError("dispatch_id is required")
        async with self.acquire() as conn, conn.transaction():
            if str(data.get("status") or "queued").strip().lower() in {"queued", "running"}:
                await require_open(conn)
            row = await conn.fetchrow(
                """
                INSERT INTO strategy_factory_dispatches
                    (dispatch_id, status, execution_mode, requested_at, started_at, completed_at, run_id, message, error, metadata)
                VALUES ($1, $2, $3, COALESCE($4, CURRENT_TIMESTAMP), $5, $6, $7, $8, $9, $10)
                ON CONFLICT (dispatch_id) DO UPDATE SET
                    status = EXCLUDED.status,
                    execution_mode = EXCLUDED.execution_mode,
                    requested_at = EXCLUDED.requested_at,
                    started_at = EXCLUDED.started_at,
                    completed_at = EXCLUDED.completed_at,
                    run_id = EXCLUDED.run_id,
                    message = EXCLUDED.message,
                    error = EXCLUDED.error,
                    metadata = EXCLUDED.metadata,
                    updated_at = CURRENT_TIMESTAMP
                WHERE EXCLUDED.status <> 'queued'
                  AND strategy_factory_dispatches.status IN ('queued', 'running')
                  AND (strategy_factory_dispatches.run_id IS NULL OR strategy_factory_dispatches.run_id = EXCLUDED.run_id)
                RETURNING *
                """,
                dispatch_id,
                str(data.get("status") or "queued"),
                str(data.get("execution_mode") or "legacy_primary"),
                self._coerce_timestamp(data.get("requested_at")),
                self._coerce_timestamp(data.get("started_at")),
                self._coerce_timestamp(data.get("completed_at")),
                str(data.get("run_id") or "").strip() or None,
                data.get("message"),
                data.get("error"),
                bounded_json_text(
                    "strategy_factory_dispatches.metadata",
                    data.get("metadata") or {},
                    max_bytes=strategy_json_field_max_bytes(),
                ),
            )
            if row is None:
                row = await conn.fetchrow(
                    "SELECT * FROM strategy_factory_dispatches WHERE dispatch_id = $1", dispatch_id
                )
        if not row:
            raise RuntimeError("No matching dispatch after write")
        return self._decode_factory_dispatch(dict(row))

    async def update_strategy_factory_dispatch(self, dispatch_id: str, **kwargs) -> Optional[dict]:
        # Compare and set the queue state in one SQL statement. Two independent
        # standalone runners may have selected the same queued row.
        expected = kwargs.pop("expected_status", None)
        if expected is not None:
            async with self.acquire() as conn, conn.transaction():
                # Acquire SQLite's writer lock before reading the pause flag.
                # A paused claim rolls back before its receipt can escape.
                row = await conn.fetchrow(
                    """
                    UPDATE strategy_factory_dispatches
                    SET status = $1, started_at = COALESCE($2, started_at),
                        completed_at = COALESCE($3, completed_at), run_id = COALESCE($4, run_id),
                        message = COALESCE($5, message), error = $6, metadata = COALESCE($7, metadata),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE dispatch_id = $8 AND status = $9
                      AND status IN ('queued', 'running')
                      AND (run_id IS NULL OR $4 IS NULL OR run_id = $4)
                    RETURNING *
                    """,
                    kwargs["status"], self._coerce_timestamp(kwargs.get("started_at")),
                    self._coerce_timestamp(kwargs.get("completed_at")), kwargs.get("run_id"),
                    kwargs.get("message"), kwargs.get("error"),
                    bounded_json_text(
                        "strategy_factory_dispatches.metadata", kwargs["metadata"],
                        max_bytes=strategy_json_field_max_bytes(),
                    ) if "metadata" in kwargs else None,
                    dispatch_id, expected,
                )
                if str(kwargs.get("status")).strip().lower() in {"queued", "running"}:
                    await require_open(conn)
            return self._decode_factory_dispatch(dict(row)) if row else None
        existing = await self.get_strategy_factory_dispatch(dispatch_id)
        if not existing:
            return None
        merged = {**existing, **dict(kwargs or {}), "dispatch_id": dispatch_id}
        return await self.create_strategy_factory_dispatch(merged)

    async def get_strategy_factory_dispatch(self, dispatch_id: str) -> Optional[dict]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM strategy_factory_dispatches
                WHERE dispatch_id = $1
                LIMIT 1
                """,
                dispatch_id,
            )
        if not row:
            return None
        return self._decode_factory_dispatch(dict(row))

    async def list_strategy_factory_dispatches(self, status: str | None = None, limit: int = 20) -> List[dict]:
        resolved_status = str(status or "").strip()
        resolved_limit = max(1, min(int(limit or 20), 100))
        async with self.acquire() as conn:
            if resolved_status:
                rows = await conn.fetch(
                    """
                    SELECT * FROM strategy_factory_dispatches
                    WHERE status = $1
                    ORDER BY requested_at ASC, id ASC
                    LIMIT $2
                    """,
                    resolved_status,
                    resolved_limit,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT * FROM strategy_factory_dispatches
                    ORDER BY requested_at DESC, id DESC
                    LIMIT $1
                    """,
                    resolved_limit,
                )
        return [self._decode_factory_dispatch(dict(row)) for row in rows]
