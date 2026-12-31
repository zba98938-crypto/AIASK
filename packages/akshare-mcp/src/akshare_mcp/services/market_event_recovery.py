"""Recoverable, per-provider market-event source windows.

The recovery state is deliberately stored in the existing scheduler-state
table. A failed provider keeps its original date window and is retried on the
next invocation. Partial rows are returned for diagnostics but never count as
source coverage until the provider reports a complete, non-degraded result.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from datetime import datetime, timezone
from typing import Any, Callable

_STATE_KEY = "market_event_ingest.source_recovery.v1"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _decode_state(value):
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict) or "active_window" not in value:
        raise ValueError("invalid_notice_checkpoint")
    active = value.get("active_window")
    if active is not None and (not isinstance(active, dict) or not active.get("start_iso") or not active.get("end_iso")):
        raise ValueError("invalid_notice_window")
    if "pending_items" in value and not (active and active.get("pending_write")):
        raise ValueError("orphaned_pending_notice_batch")
    return value


def _batch_digest(key, window, items):
    payload = json.dumps([key, window, items], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


async def _load_state(db, key=_STATE_KEY) -> dict[str, Any]:
    loader = getattr(db, "load_scheduler_state", None)
    if callable(loader):
        value = await loader(key)
        if value is None or value == {}:
            return {}
        return _decode_state(value.get("payload_json", value) if isinstance(value, dict) else value)
    async with db.acquire() as conn:
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS strategy_factory_scheduler_state (
                state_key TEXT PRIMARY KEY, payload_json TEXT DEFAULT '{}',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        row = await conn.fetchrow(
            "SELECT payload_json FROM strategy_factory_scheduler_state WHERE state_key = $1",
            key,
        )
    if not row:
        return {}
    value = row.get("payload_json") if hasattr(row, "get") else row[0]
    return _decode_state(value)


async def _save_state(db, payload: dict[str, Any], key=_STATE_KEY) -> None:
    data = dict(payload)
    data["state_key"] = key
    saver = getattr(db, "save_scheduler_state", None)
    if callable(saver):
        await saver(data)
        return
    encoded = json.dumps({k: v for k, v in data.items() if k != "state_key"}, ensure_ascii=False, separators=(",", ":"))
    async with db.acquire() as conn:
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS strategy_factory_scheduler_state (
                state_key TEXT PRIMARY KEY, payload_json TEXT DEFAULT '{}',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        await conn.execute(
            """INSERT INTO strategy_factory_scheduler_state(state_key,payload_json,updated_at)
               VALUES($1,$2,CURRENT_TIMESTAMP)
               ON CONFLICT(state_key) DO UPDATE SET payload_json=EXCLUDED.payload_json,
               updated_at=CURRENT_TIMESTAMP""",
            key,
            encoded,
        )


def _result_parts(value: Any, provider: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if isinstance(value, dict):
        items = [dict(item) for item in value.get("items") or [] if isinstance(item, dict)]
        statuses = value.get("sources") or {}
        status = dict(statuses.get(provider) or {}) if isinstance(statuses, dict) else {}
        return items, status
    if isinstance(value, list):
        return [dict(item) for item in value if isinstance(item, dict)], {"status": "ok", "fetched": len(value), "degraded": False}
    return [], {"status": "degraded", "fetched": 0, "reason": "invalid_fetch_result"}


def _available(status: dict[str, Any]) -> bool:
    return (
        str(status.get("status") or "").lower() in {"ok", "complete", "available"}
        and not bool(status.get("degraded"))
        and not bool(status.get("quota_exhausted"))
        and not bool(status.get("incomplete"))
    )


async def fetch_required_sources_with_recovery(
    db,
    fetch: Callable[[str, str, str], Any],
    *,
    start_iso: str,
    end_iso: str,
    required_sources: list[str],
    source_retry_budget: int = 1,
    now_iso: str | None = None,
    state_key: str = _STATE_KEY,
    defer_ack: bool = False,
) -> dict[str, Any]:
    """Fetch each required source and persist an exact-window recovery cursor."""

    requested = list(dict.fromkeys(str(source).strip() for source in required_sources if str(source).strip()))
    previous = await _load_state(db, state_key)
    active = previous.get("active_window") if isinstance(previous.get("active_window"), dict) else None
    if active and active.get("start_iso") and active.get("end_iso"):
        window = {"start_iso": str(active["start_iso"]), "end_iso": str(active["end_iso"])}
        # Re-fetch the original source set so the receipt includes the whole window.
        providers = list(dict.fromkeys(active.get("required_sources") or [
            *previous.get("source_status", {}), *active.get("missing_sources", []), *requested,
        ]))
        recovery = True
    else:
        window = {"start_iso": str(start_iso), "end_iso": str(end_iso)}
        providers = requested[:]
        recovery = False

    # Replay the exact source batch after an interrupted write. Disclosure
    # pages may change while the worker is offline.
    if recovery and active.get("pending_write"):
        items = previous.get("pending_items")
        if not isinstance(items, list) or not all(isinstance(row, dict) for row in items):
            raise ValueError("invalid_pending_notice_batch")
        if previous.get("window") != window or previous.get("batch_digest") != _batch_digest(state_key, window, items):
            raise ValueError("invalid_pending_notice_digest")
        receipt = {k: previous[k] for k in ("window", "source_status", "coverage", "batch_digest")}
        receipt.update(active_window=None, last_recovered_at=now_iso or _now_iso())
        if not defer_ack:
            raise ValueError("pending_notice_batch_requires_write_ack")
        return {
            "pending_ack": (state_key, receipt), "status": "recovered",
            "items": items, "coverage": receipt["coverage"], "recovered_window": window,
            "cursor": {"active_window": None}, "source_status": receipt["source_status"],
            "replayed_write": True,
        }

    all_items: list[dict[str, Any]] = []
    source_status: dict[str, Any] = {}
    available: list[str] = []
    for provider in providers:
        attempts = max(0, int(source_retry_budget)) + 1
        result: Any = None
        status: dict[str, Any] = {}
        for _ in range(attempts):
            try:
                result = fetch(window["start_iso"], window["end_iso"], provider)
                if inspect.isawaitable(result):
                    result = await result
                items, status = _result_parts(result, provider)
                if _available(status):
                    all_items.extend(items)
                    break
            except Exception as exc:
                status = {"status": "degraded", "fetched": 0, "reason": f"{type(exc).__name__}: {exc}"}
        source_status[provider] = status
        if _available(status):
            available.append(provider)
        elif not recovery:
            # Stop at the first required-source failure. The remaining
            # providers stay in the checkpoint and are not silently treated
            # as covered by a partial window.
            break

    remaining = [provider for provider in providers if provider not in available]
    coverage = {"required": len(providers), "available": len(available), "missing": remaining}
    if remaining:
        state = {
            "active_window": {
                **window,
                "required_sources": providers,
                "missing_sources": remaining,
                "retry_sources": [provider for provider in providers if provider not in available],
            },
            "source_status": source_status,
            "last_attempt_at": now_iso or _now_iso(),
        }
        await _save_state(db, state, state_key)
        return {
            "status": "blocked",
            "items": all_items,
            "coverage": coverage,
            "cursor": {"active_window": {**window, "missing_sources": remaining}},
            "source_status": source_status,
        }

    receipt = {"active_window": None, "source_status": source_status, "coverage": coverage,
               "window": window, "last_recovered_at": now_iso or _now_iso()}
    if defer_ack:
        receipt["batch_digest"] = _batch_digest(state_key, window, all_items)
        await _save_state(db, {
            **receipt,
            "pending_items": all_items,
            "active_window": {**window, "required_sources": providers, "pending_write": True},
        }, state_key)
    else:
        await _save_state(db, receipt, state_key)
    return {
        **({"pending_ack": (state_key, receipt)} if defer_ack else {}),
        "status": "recovered" if recovery else "ok",
        "items": all_items,
        "coverage": coverage,
        "recovered_window": window if recovery else None,
        "cursor": {"active_window": None},
        "source_status": source_status,
    }
