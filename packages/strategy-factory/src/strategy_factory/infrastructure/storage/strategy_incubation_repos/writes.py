from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, List, Optional

from aiask_quant_core.storage.sqlite.paper_fills import write_fill, write_position
from aiask_quant_core.storage.trade_audit_writer import aggregate_trade_position

from ._base import (
    _coerce_ts,
    _safe_float,
    _string,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class _IncWritesMixin:
    async def get_strategy_trade_position(self, position_id: str) -> Optional[dict]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM strategy_trade_positions WHERE position_id = $1",
                str(position_id),
            )
        return dict(row) if row else None

    async def list_strategy_trade_positions(
        self,
        strategy_id: Optional[str] = None,
        account_id: Optional[str] = None,
        code: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 200,
    ) -> List[dict]:
        async with self.acquire() as conn:
            sql = "SELECT * FROM strategy_trade_positions WHERE 1=1"
            params: list[Any] = []
            idx = 1
            if strategy_id:
                sql += f" AND strategy_id = ${idx}"
                params.append(strategy_id)
                idx += 1
            if account_id:
                sql += f" AND account_id = ${idx}"
                params.append(account_id)
                idx += 1
            if code:
                sql += f" AND code = ${idx}"
                params.append(code)
                idx += 1
            if status:
                sql += f" AND status = ${idx}"
                params.append(status)
                idx += 1
            sql += f" ORDER BY COALESCE(closed_at, opened_at, created_at) DESC LIMIT ${idx}"
            params.append(max(1, min(int(limit or 200), 5000)))
            rows = await conn.fetch(sql, *params)
        return [dict(row) for row in rows]

    async def save_strategy_trade_position(self, position: dict) -> dict:
        payload = dict(position or {})
        for key in ("opened_at", "closed_at", "last_trade_time", "entry_ts", "exit_ts"):
            payload[key] = _coerce_ts(payload.get(key))
        async with self.acquire() as conn:
            return await write_position(conn, payload, returning=True)

    async def list_strategy_trade_position_fills(
        self,
        *,
        position_id: Optional[str] = None,
        strategy_id: Optional[str] = None,
        limit: int = 500,
    ) -> List[dict]:
        async with self.acquire() as conn:
            sql = "SELECT * FROM strategy_trade_position_fills WHERE 1=1"
            params: list[Any] = []
            idx = 1
            if position_id:
                sql += f" AND position_id = ${idx}"
                params.append(position_id)
                idx += 1
            if strategy_id:
                sql += f" AND strategy_id = ${idx}"
                params.append(strategy_id)
                idx += 1
            sql += f" ORDER BY trade_time ASC, created_at ASC LIMIT ${idx}"
            params.append(max(1, min(int(limit or 500), 5000)))
            rows = await conn.fetch(sql, *params)
        return [dict(row) for row in rows]

    async def save_strategy_trade_position_fill(self, fill: dict) -> dict:
        async with self.acquire() as conn:
            return await write_fill(conn, dict(fill or {}), returning=True)

    @staticmethod
    def _aggregate_trade_position(existing: Optional[dict], fills: list[dict]) -> dict:
        return aggregate_trade_position(existing, fills)

    async def _enrich_trade_position_price_path(self, position: Optional[dict]) -> dict:
        payload = dict(position or {})
        entry_ts = _coerce_ts(payload.get("entry_ts") or payload.get("opened_at"))
        # For an open position last_trade_time is the entry time, not an exit.
        # Falling back to it here collapses the audit window to the entry day.
        exit_ts = _coerce_ts(payload.get("exit_ts") or payload.get("closed_at"))
        if exit_ts is None and str(payload.get("status") or "").strip().lower() == "closed":
            exit_ts = _coerce_ts(payload.get("last_trade_time"))
        entry_avg_price = _safe_float(payload.get("entry_avg_price"))
        code = _string(payload.get("code"))
        direction = _string(payload.get("direction")).lower() or "long"
        if not code or entry_avg_price is None or entry_avg_price <= 0 or entry_ts is None:
            payload["price_path_audit_status"] = "missing_entry_context"
            return payload
        if not hasattr(self.market, "get_klines"):
            payload["price_path_audit_status"] = "missing_kline_source"
            return payload
        start_date = entry_ts.date().isoformat() if isinstance(entry_ts, datetime) else str(entry_ts)
        resolved_end_ts = exit_ts or _utc_now()
        end_date = (
            resolved_end_ts.date().isoformat()
            if isinstance(resolved_end_ts, datetime)
            else str(resolved_end_ts)
        )
        try:
            klines = await self.market.get_klines(code, start_date=start_date, end_date=end_date)
        except Exception:
            payload["price_path_audit_status"] = "missing_kline"
            return payload
        if not klines:
            payload["price_path_audit_status"] = "missing_kline"
            return payload
        favorable_moves: list[float] = []
        adverse_moves: list[float] = []
        for item in klines:
            high = _safe_float(dict(item).get("high"))
            low = _safe_float(dict(item).get("low"))
            if high is None or low is None:
                continue
            if direction == "short":
                favorable_moves.append((entry_avg_price - low) / entry_avg_price)
                adverse_moves.append((entry_avg_price - high) / entry_avg_price)
            else:
                favorable_moves.append((high - entry_avg_price) / entry_avg_price)
                adverse_moves.append((low - entry_avg_price) / entry_avg_price)
        payload["mfe"] = round(max(favorable_moves), 6) if favorable_moves else None
        payload["mae"] = round(min(adverse_moves), 6) if adverse_moves else None
        payload["price_path_audit_status"] = (
            "audited_closed_position"
            if str(payload.get("status") or "") == "closed"
            else "audited_open_position"
        )
        return payload

    async def refresh_strategy_trade_position(self, position_id: str) -> Optional[dict]:
        fills = await self.list_strategy_trade_position_fills(position_id=str(position_id), limit=2000)
        if not fills:
            return await self.get_strategy_trade_position(position_id)
        existing = await self.get_strategy_trade_position(position_id)
        aggregate = self._aggregate_trade_position(existing, fills)
        aggregate["position_id"] = str(position_id)
        aggregate = await self._enrich_trade_position_price_path(aggregate)
        return await self.save_strategy_trade_position(aggregate)
