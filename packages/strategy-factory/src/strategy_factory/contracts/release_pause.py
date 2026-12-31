"""Persistent SQLite admission barrier shared by queue and promotion writers."""

from uuid import uuid4

from .evidence import canonical, token

PAUSE_KEY = "factory" + ".release.pause.v1"


class ReleasePaused(RuntimeError):
    def __init__(self):
        super().__init__("release_paused")


async def require_open(conn):
    # Check in the mutation transaction. Even a malformed row blocks admission.
    if await conn.fetchval(
        "SELECT 1 FROM strategy_factory_scheduler_state WHERE state_key=$1", PAUSE_KEY
    ):
        raise ReleasePaused()


async def pause(db, reason):
    if not token(reason):
        raise ValueError("missing_pause_reason")
    marker = dict(generation=uuid4().hex, reason=reason)
    async with db.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """INSERT INTO strategy_factory_scheduler_state(state_key,payload_json)
            VALUES ($1,$2) ON CONFLICT(state_key) DO NOTHING RETURNING state_key""",
            PAUSE_KEY,
            canonical(marker),
        )
        if not row:
            raise ReleasePaused()
    return marker


async def resume(db, marker):
    async with db.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """DELETE FROM strategy_factory_scheduler_state
            WHERE state_key=$1 AND payload_json=$2 RETURNING state_key""",
            PAUSE_KEY,
            canonical(marker),
        )
        if not row:
            raise RuntimeError("stale_pause")
        if await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM strategy_factory_dispatches WHERE status='running')
            OR EXISTS(SELECT 1 FROM factory_run_ledger WHERE status='running')
            OR EXISTS(SELECT 1 FROM factory_run_locks)"""):
            raise RuntimeError("drain_required")
