"""Shared formatting and coverage checks for the two market-data audits."""

import logging
from typing import Any

logger = logging.getLogger(__name__)

def _normalize_codes(raw: Any) -> list[str]:
    """Accept comma-separated string, list, or None and produce a clean list."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        items = [str(x) for x in raw]
    else:
        items = str(raw).replace(";", ",").split(",")
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        code = str(item or "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        out.append(code)
    return out


def _format_error(*, task_type: str, reason: str, **context: Any) -> str:
    """Build a structured, grep-friendly one-line error message.

    Format::

        [audit_sync_<task_type>] reason=<reason> task_type=<type> key1=v1 key2=v2

    All contextual values are best-effort stringified and truncated; the
    intent is that ``sync_tasks.error_message`` always carries a stable
    prefix that operators can grep for.
    """
    pieces = [f"reason={reason}", f"task_type={task_type}"]
    for key, value in context.items():
        text = "" if value is None else str(value)
        pieces.append(f"{key}={text[:200]}")
    return f"[audit_sync_{task_type}] " + " ".join(pieces)


async def _table_counts(tables: list[str]) -> dict[str, int]:
    from akshare_mcp.storage import get_db

    db = get_db()
    out: dict[str, int] = {}
    async with db.acquire() as conn:
        for name in tables:
            try:
                cnt = await conn.fetchval(f"SELECT COUNT(*) FROM {name}")
                out[name] = int(cnt or 0)
            except Exception as exc:
                out[name] = -1
                logger.debug("count(%s) failed: %s", name, exc)
    return out
