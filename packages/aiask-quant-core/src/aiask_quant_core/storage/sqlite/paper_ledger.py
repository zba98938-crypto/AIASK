"""Paper execution ledger. Every operation borrows the caller's SQLite handle."""

from __future__ import annotations

import json
import logging
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, List, Optional

from ..runtime_hooks import StorageContext
from .repository import SQLiteRepository

logger = logging.getLogger(__name__)

_UPSERT_POSITION = """
INSERT INTO paper_positions
    (account_id, stock_code, stock_name, quantity, cost_price, current_price, market_value, profit_rate, created_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
ON CONFLICT (account_id, stock_code) DO UPDATE SET
    stock_name = EXCLUDED.stock_name,
    quantity = EXCLUDED.quantity,
    cost_price = EXCLUDED.cost_price,
    current_price = EXCLUDED.current_price,
    market_value = EXCLUDED.market_value,
    profit_rate = EXCLUDED.profit_rate,
    updated_at = CASE WHEN
           paper_positions.stock_name IS NOT EXCLUDED.stock_name
        OR paper_positions.quantity IS NOT EXCLUDED.quantity
        OR paper_positions.cost_price IS NOT EXCLUDED.cost_price
        OR paper_positions.current_price IS NOT EXCLUDED.current_price
        OR paper_positions.market_value IS NOT EXCLUDED.market_value
        OR paper_positions.profit_rate IS NOT EXCLUDED.profit_rate
        THEN CURRENT_TIMESTAMP ELSE paper_positions.updated_at END
"""


def _safe_rules_dict(value) -> dict:
    """Convert risk_rules-like values to a dict before JSON serialization."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except Exception as _swallowed:
            logger.warning("invalid paper account risk_rules (%s): %s", type(_swallowed).__name__, _swallowed)
            pass
    return {}


@dataclass(frozen=True)
class _BorrowedHandle:
    connection: Any
    storage_context: StorageContext = StorageContext()

    def acquire(self):
        return nullcontext(self.connection)


class PaperLedgerRepository(SQLiteRepository):
    """Ledger SQL works with an adapter or the caller's live transaction."""

    @classmethod
    def for_connection(cls, connection: Any) -> PaperLedgerRepository:
        return cls(_BorrowedHandle(connection))

    async def get_paper_account(self, account_id: str) -> Optional[dict]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM paper_accounts WHERE id = $1 LIMIT 1",
                account_id,
            )
        return dict(row) if row else None

    async def get_paper_account_by_strategy(self, strategy_id: str) -> Optional[dict]:
        async with self.acquire() as conn:
            exclusions_present = bool(await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_evidence_exclusions')"
            ))
            exclusion_filter = (
                "AND NOT EXISTS (SELECT 1 FROM paper_evidence_exclusions e "
                "WHERE e.account_id = paper_accounts.id)"
                if exclusions_present else ""
            )
            row = await conn.fetchrow(
                f"""SELECT * FROM paper_accounts
                   WHERE strategy_id = $1 AND COALESCE(status, 'active') = 'active'
                     {exclusion_filter}
                   ORDER BY created_at LIMIT 1""",
                strategy_id,
            )
        return dict(row) if row else None

    async def save_paper_account(self, account: dict) -> dict:
        payload = dict(account or {})
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO paper_accounts
                    (id, user_id, name, initial_capital, current_capital, total_value, risk_rules,
                     strategy_id, account_type, incubation_stage, promotion_candidate, archived_reason, status, created_at, updated_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7,
                        $8, $9, $10, $11, $12, $13, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT (id) DO UPDATE SET
                    user_id = EXCLUDED.user_id,
                    name = EXCLUDED.name,
                    initial_capital = EXCLUDED.initial_capital,
                    current_capital = EXCLUDED.current_capital,
                    total_value = EXCLUDED.total_value,
                    risk_rules = EXCLUDED.risk_rules,
                    strategy_id = EXCLUDED.strategy_id,
                    account_type = EXCLUDED.account_type,
                    incubation_stage = EXCLUDED.incubation_stage,
                    promotion_candidate = EXCLUDED.promotion_candidate,
                    archived_reason = EXCLUDED.archived_reason,
                    status = EXCLUDED.status,
                    updated_at = CASE WHEN
                           paper_accounts.user_id IS NOT EXCLUDED.user_id
                        OR paper_accounts.name IS NOT EXCLUDED.name
                        OR paper_accounts.initial_capital IS NOT EXCLUDED.initial_capital
                        OR paper_accounts.current_capital IS NOT EXCLUDED.current_capital
                        OR paper_accounts.total_value IS NOT EXCLUDED.total_value
                        OR paper_accounts.risk_rules IS NOT EXCLUDED.risk_rules
                        OR paper_accounts.strategy_id IS NOT EXCLUDED.strategy_id
                        OR paper_accounts.account_type IS NOT EXCLUDED.account_type
                        OR paper_accounts.incubation_stage IS NOT EXCLUDED.incubation_stage
                        OR paper_accounts.promotion_candidate IS NOT EXCLUDED.promotion_candidate
                        OR paper_accounts.archived_reason IS NOT EXCLUDED.archived_reason
                        OR paper_accounts.status IS NOT EXCLUDED.status
                        THEN CURRENT_TIMESTAMP ELSE paper_accounts.updated_at END
                RETURNING *
                """,
                str(payload.get('id') or ''),
                payload.get('user_id') or 'default',
                str(payload.get('name') or 'paper_account'),
                float(payload.get('initial_capital') or 0.0),
                float(payload.get('current_capital') or 0.0),
                float(payload.get('total_value') or 0.0),
                json.dumps(_safe_rules_dict(payload.get('risk_rules')), ensure_ascii=False, default=str),
                payload.get('strategy_id'),
                payload.get('account_type') or 'manual',
                payload.get('incubation_stage') or 'warmup',
                bool(payload.get('promotion_candidate')),
                payload.get('archived_reason'),
                payload.get('status') or 'active',
            )
        return dict(row)

    async def update_paper_account_status(
        self,
        account_id: str,
        status: str,
        stage=None,
        promotion_candidate=None,
        observation_candidate=None,
    ) -> Optional[dict]:
        if promotion_candidate is None and observation_candidate is not None:
            promotion_candidate = False
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE paper_accounts
                SET status = $2,
                    incubation_stage = COALESCE($3, incubation_stage),
                    promotion_candidate = COALESCE($4, promotion_candidate),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = $1
                RETURNING *
                """,
                account_id,
                status,
                stage,
                promotion_candidate,
            )
        return dict(row) if row else None

    async def list_strategy_paper_orders(self, strategy_id: str, signal_date = None, status: Optional[str] = None, limit: int = 200) -> List[dict]:
        async with self.acquire() as conn:
            sql = "SELECT * FROM paper_orders WHERE strategy_id = $1"
            params: list = [strategy_id]
            idx = 2
            if signal_date is not None:
                sql += f" AND signal_date = ${idx}"
                params.append(signal_date)
                idx += 1
            if status:
                sql += f" AND status = ${idx}"
                params.append(status)
                idx += 1
            sql += f" ORDER BY created_at DESC LIMIT ${idx}"
            params.append(max(1, min(int(limit or 200), 2000)))
            rows = await conn.fetch(sql, *params)
        return [dict(row) for row in rows]

    async def list_strategy_paper_trades(
        self,
        strategy_id: str,
        account_id: Optional[str] = None,
        limit: int = 500,
    ) -> List[dict]:
        async with self.acquire() as conn:
            sql = "SELECT * FROM paper_trades WHERE strategy_id = $1"
            params: list = [strategy_id]
            idx = 2
            if account_id:
                sql += f" AND account_id = ${idx}"
                params.append(account_id)
                idx += 1
            sql += f" ORDER BY trade_time DESC, created_at DESC LIMIT ${idx}"
            params.append(max(1, min(int(limit or 500), 5000)))
            rows = await conn.fetch(sql, *params)
        return [dict(row) for row in rows]

    async def save_paper_order(self, order: dict) -> dict:
        payload = dict(order or {})
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO paper_orders
                    (account_id, strategy_id, signal_date, source, code, direction, shares, price,
                     order_type, stop_price, status, commission, reason, filled_at, signal_id, position_id,
                     created_at, updated_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8,
                        $9, $10, $11, $12, $13, $14, $15, $16, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                RETURNING *
                """,
                payload.get('account_id'),
                payload.get('strategy_id'),
                payload.get('signal_date'),
                payload.get('source') or 'manual',
                payload.get('code'),
                payload.get('direction'),
                int(payload.get('shares') or 0),
                payload.get('price'),
                payload.get('order_type') or 'market',
                payload.get('stop_price'),
                payload.get('status') or 'pending',
                float(payload.get('commission') or 0.0),
                payload.get('reason'),
                payload.get('filled_at'),
                payload.get('signal_id'),
                payload.get('position_id'),
            )
        return dict(row)

    async def update_paper_order(self, order_id: int, updates: dict) -> Optional[dict]:
        payload = dict(updates or {})
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE paper_orders
                SET price = COALESCE($2, price),
                    shares = COALESCE($3, shares),
                    status = COALESCE($4, status),
                    commission = COALESCE($5, commission),
                    reason = COALESCE($6, reason),
                    filled_at = COALESCE($7, filled_at),
                    signal_id = COALESCE($8, signal_id),
                    position_id = COALESCE($9, position_id),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = $1
                RETURNING *
                """,
                int(order_id),
                payload.get('price'),
                payload.get('shares'),
                payload.get('status'),
                payload.get('commission'),
                payload.get('reason'),
                payload.get('filled_at'),
                payload.get('signal_id'),
                payload.get('position_id'),
            )
        return dict(row) if row else None

    async def list_paper_positions(self, account_id: str) -> List[dict]:
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM paper_positions WHERE account_id=$1 ORDER BY stock_code",
                account_id,
            )
        return [dict(row) for row in rows]

    async def save_paper_position(self, position: dict) -> dict:
        payload = dict(position or {})
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                _UPSERT_POSITION + " RETURNING *",
                payload.get('account_id'),
                payload.get('stock_code'),
                payload.get('stock_name') or payload.get('stock_code') or '',
                int(payload.get('quantity') or 0),
                float(payload.get('cost_price') or 0.0),
                payload.get('current_price'),
                payload.get('market_value'),
                payload.get('profit_rate'),
            )
        return dict(row)

    async def save_paper_trade(self, trade: dict) -> dict:
        payload = dict(trade or {})
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO paper_trades
                    (id, account_id, stock_code, stock_name, trade_type, price, quantity, amount, commission,
                     trade_time, reason, strategy_id, source_order_id, signal_id, position_id, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, CURRENT_TIMESTAMP)
                RETURNING *
                """,
                str(payload.get('id') or ''),
                payload.get('account_id'),
                payload.get('stock_code'),
                payload.get('stock_name') or payload.get('stock_code') or '',
                payload.get('trade_type'),
                float(payload.get('price') or 0.0),
                int(payload.get('quantity') or 0),
                float(payload.get('amount') or 0.0),
                float(payload.get('commission') or 0.0),
                payload.get('trade_time'),
                payload.get('reason'),
                payload.get('strategy_id'),
                payload.get('source_order_id'),
                payload.get('signal_id'),
                payload.get('position_id'),
            )
        return dict(row)

    async def update_paper_trade_linkage(self, trade_id: str, updates: dict) -> Optional[dict]:
        payload = dict(updates or {})
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE paper_trades
                SET strategy_id = COALESCE($2, strategy_id),
                    source_order_id = COALESCE($3, source_order_id),
                    signal_id = COALESCE($4, signal_id),
                    position_id = COALESCE($5, position_id)
                WHERE id = $1
                RETURNING *
                """,
                str(trade_id),
                payload.get("strategy_id"),
                payload.get("source_order_id"),
                payload.get("signal_id"),
                payload.get("position_id"),
            )
        return dict(row) if row else None

    async def save_paper_nav(self, nav: dict) -> dict:
        payload = dict(nav or {})
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO paper_nav
                    (account_id, nav_date, total_value, cash, market_value, daily_return, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, CURRENT_TIMESTAMP)
                ON CONFLICT (account_id, nav_date) DO UPDATE SET
                    total_value = EXCLUDED.total_value,
                    cash = EXCLUDED.cash,
                    market_value = EXCLUDED.market_value,
                    daily_return = EXCLUDED.daily_return
                RETURNING *
                """,
                payload.get('account_id'),
                payload.get('nav_date'),
                float(payload.get('total_value') or 0.0),
                float(payload.get('cash') or 0.0),
                float(payload.get('market_value') or 0.0),
                payload.get('daily_return'),
            )
        return dict(row)

    async def get_paper_nav_rows(self, account_id: str, limit: int = 60) -> List[dict]:
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM paper_nav WHERE account_id = $1 ORDER BY nav_date DESC LIMIT $2",
                account_id,
                max(1, min(int(limit or 60), 365)),
            )
        return [dict(row) for row in rows]

    async def get_paper_order_summary(self, account_id: str) -> dict:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT
                    COALESCE((SELECT COUNT(*) FROM paper_orders WHERE account_id = $1), 0) AS total_orders,
                    COALESCE((SELECT COUNT(*) FROM paper_orders WHERE account_id = $1 AND status = 'filled'), 0) AS filled_orders,
                    COALESCE((SELECT COUNT(*) FROM paper_trades WHERE account_id = $1), 0) AS total_trades,
                    COALESCE((SELECT SUM(amount) FROM paper_trades WHERE account_id = $1), 0) AS trade_amount
                """,
                account_id,
            )
        return {
            'total_orders': int((row or {}).get('total_orders') or 0),
            'filled_orders': int((row or {}).get('filled_orders') or 0),
            'total_trades': int((row or {}).get('total_trades') or 0),
            'trade_amount': float((row or {}).get('trade_amount') or 0.0),
        }

    async def sellable_quantity(self, account_id: str, code: str):
        async with self.acquire() as conn:
            return await conn.fetchval(
                """SELECT COALESCE(SUM(
                       CASE WHEN trade_type='buy' AND DATE(trade_time) < CURRENT_DATE THEN quantity
                            WHEN trade_type='sell' THEN -quantity
                            ELSE 0 END
                   ), 0)
                   FROM paper_trades
                   WHERE account_id=$1 AND stock_code=$2""",
                account_id, code
            )

    async def get_position(self, account_id: str, code: str) -> dict | None:
        async with self.acquire() as conn:
            return await conn.fetchrow(
                "SELECT * FROM paper_positions WHERE account_id = $1 AND stock_code = $2",
                account_id, code,
            )

    async def positions_for_refresh(self, account_id: str) -> list[dict]:
        async with self.acquire() as conn:
            return await conn.fetch("SELECT * FROM paper_positions WHERE account_id=$1", account_id)

    async def list_account_trades(self, account_id: str) -> list[dict]:
        async with self.acquire() as conn:
            return await conn.fetch(
                "SELECT * FROM paper_trades WHERE account_id=$1 ORDER BY trade_time, created_at, id",
                account_id,
            )

    async def active_account_for_user(self, user_id: str) -> dict | None:
        async with self.acquire() as conn:
            return await conn.fetchrow(
                "SELECT id FROM paper_accounts WHERE user_id = $1 AND COALESCE(status, 'active') <> 'archived' ORDER BY created_at LIMIT 1",
                user_id
            )

    async def create_default_account(self, account_id: str, user_id: str, name: str, initial_capital: float) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """INSERT INTO paper_accounts (id, user_id, name, initial_capital, current_capital, total_value, created_at)
                   VALUES ($1, $2, $3, $4, $4, $4, CURRENT_TIMESTAMP)""",
                account_id, user_id, name, initial_capital
            )

    async def trade_cash_delta(self, account_id: str):
        async with self.acquire() as conn:
            return await conn.fetchval(
                """
                SELECT COALESCE(SUM(
                    CASE
                        WHEN trade_type = 'buy' THEN -(amount + COALESCE(commission, 0))
                        WHEN trade_type = 'sell' THEN (amount - COALESCE(commission, 0))
                        ELSE 0
                    END
                ), 0)
                FROM paper_trades
                WHERE account_id = $1
                """,
                account_id,
            )

    async def positions_market_value(self, account_id: str):
        async with self.acquire() as conn:
            return await conn.fetchval(
                "SELECT COALESCE(SUM(market_value), 0) FROM paper_positions WHERE account_id = $1",
                account_id,
            )

    async def set_account_totals(self, account_id: str, current_capital: float, total_value: float) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE paper_accounts SET current_capital=$1, total_value=$2, updated_at=CURRENT_TIMESTAMP WHERE id=$3",
                current_capital,
                total_value,
                account_id,
            )

    async def replace_positions(self, account_id: str, rows: list[dict]) -> None:
        async with self.acquire() as conn:
            await conn.execute("DELETE FROM paper_positions WHERE account_id=$1", account_id)
            for row in rows:
                await conn.execute(
                    _UPSERT_POSITION,
                    account_id,
                    row.get("stock_code"),
                    row.get("stock_name"),
                    int(row.get("quantity") or 0),
                    float(row.get("cost_price") or 0.0),
                    float(row.get("current_price") or 0.0),
                    float(row.get("market_value") or 0.0),
                    float(row.get("profit_rate") or 0.0),
                )

    async def insert_execution_trade(
        self, *, trade_id: str, account_id: str, code: str, trade_type: str,
        price: float, shares: int, amount: float, commission: float, strategy_id: str | None,
        source_order_id: str | None, signal_id: str | None, position_id: str,
    ) -> None:
        """Live paper fills use SQLite's clock for both timestamps."""
        async with self.acquire() as conn:
            await conn.execute(
                """INSERT INTO paper_trades
                   (id, account_id, stock_code, stock_name, trade_type, price, quantity, amount, commission,
                    strategy_id, source_order_id, signal_id, position_id, trade_time, created_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                trade_id, account_id, code, code, trade_type, price, shares, amount,
                commission, strategy_id, source_order_id, signal_id, position_id,
            )

    async def open_position(self, account_id: str, code: str, shares: int, price: float, amount: float) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """INSERT INTO paper_positions
                   (account_id, stock_code, stock_name, quantity, cost_price, current_price, market_value, profit_rate, created_at, updated_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""",
                account_id, code, code, shares, price, price, amount, 0.0
            )

    async def update_position_cost(
        self, account_id: str, code: str, quantity: int, cost: float, price: float,
        market_value: float, profit_rate: float,
    ) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """UPDATE paper_positions
                   SET quantity=$1, cost_price=$2, current_price=$3,
                       market_value=$4, profit_rate=$5, updated_at=CURRENT_TIMESTAMP
                   WHERE account_id=$6 AND stock_code=$7""",
                quantity, cost, price, market_value, profit_rate, account_id, code
            )

    async def mark_position(
        self, account_id: str, code: str, quantity: int, price: float, market_value: float, profit_rate: float,
    ) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """UPDATE paper_positions
                   SET quantity=$1, current_price=$2, market_value=$3, profit_rate=$4, updated_at=CURRENT_TIMESTAMP
                   WHERE account_id=$5 AND stock_code=$6""",
                quantity, price, market_value, profit_rate, account_id, code
            )

    async def remove_position(self, account_id: str, code: str) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "DELETE FROM paper_positions WHERE account_id=$1 AND stock_code=$2",
                account_id, code,
            )

    async def append_order_event(
        self, order_id: str, account_id: str | None, code: str | None, event_type: str, event_object: dict,
    ) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """INSERT INTO order_events (order_id, account_id, code, event_type, payload, created_at)
                   VALUES ($1, $2, $3, $4, $5, CURRENT_TIMESTAMP)""",
                str(order_id), account_id, code, event_type, json.dumps(event_object)
            )
