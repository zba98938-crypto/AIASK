"""Shared paper-account conversions, identifiers and adapter capability checks."""
from __future__ import annotations

import inspect
import json
import logging
from datetime import date, datetime, timezone
from typing import Optional
from uuid import NAMESPACE_URL, uuid4, uuid5

logger = logging.getLogger(__name__)


def _safe_rules_dict(value) -> dict:
    """将 risk_rules 字段安全地转换为 dict，防止反复 json.dumps 造成多层嵌套。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except Exception as _swallowed:
            logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            pass
    return {}

DEFAULT_INCUBATION_CAPITAL = 100000.0
DEFAULT_INCUBATION_RULES = {
    'max_position_pct': 25.0,
    'max_drawdown_pct': 18.0,
    'stop_loss_pct': 8.0,
}


def _safe_float(value, default: float = 0.0) -> float:
    try:
        if value is None:
            return float(default)
        return float(value)
    except Exception:
        return float(default)


def _safe_int(value, default: int = 0) -> int:
    try:
        if value is None:
            return int(default)
        return int(float(value))
    except Exception:
        return int(default)
def _parse_datetime(value) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as _swallowed:
            logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_async_db_method(db, name: str):
    """Only treat explicitly provided async methods as adapter overrides.

    ``MagicMock``/``Mock`` synthesizes arbitrary attributes on access, so
    ``hasattr`` is too permissive here and can leak un-awaited child mocks
    into fallback branches during tests.
    """
    method = getattr(db, name, None)
    if method is None or not callable(method):
        return None
    if inspect.iscoroutinefunction(method):
        return method
    if hasattr(method, "await_count"):
        return method
    return None


def _get_db_acquire(db):
    """Return a real acquire() hook, not a lazily synthesized mock child."""
    acquire = getattr(db, "acquire", None)
    if not callable(acquire):
        return None

    raw = getattr(db, "raw", None)
    target = getattr(raw, "acquire", None) if raw is not None else acquire
    if target is None or not callable(target):
        return None
    if type(target).__module__.startswith("unittest.mock"):
        return None
    return acquire


def _build_signal_id(strategy_id: str, signal: dict, signal_date: date, code: str, direction: str) -> str:
    explicit = str(signal.get("signal_id") or signal.get("id") or "").strip()
    if explicit:
        return explicit
    seed = f"{strategy_id}:{signal_date}:{code}:{direction}"
    return f"sig_{uuid5(NAMESPACE_URL, seed).hex[:16]}"


def _build_position_id(strategy_id: str, account_id: str, code: str, signal_id: str) -> str:
    seed = f"{strategy_id}:{account_id}:{code}:{signal_id}:{uuid4().hex}"
    return f"pos_{uuid5(NAMESPACE_URL, seed).hex[:16]}"


async def _find_open_trade_position(db, strategy_id: str, account_id: str, code: str) -> Optional[dict]:
    list_positions_method = _get_async_db_method(db, "list_strategy_trade_positions")
    if list_positions_method is None:
        return None
    rows = await list_positions_method(strategy_id=strategy_id, account_id=account_id, code=code, limit=20)
    for row in list(rows or []):
        status = str((row or {}).get("status") or "").strip().lower()
        if status in {"pending_entry", "open"}:
            return dict(row)
    return None


async def _save_trade_position_seed(db, payload: dict) -> Optional[dict]:
    save_method = _get_async_db_method(db, "save_strategy_trade_position")
    if save_method is None:
        return None
    return await save_method(payload)
