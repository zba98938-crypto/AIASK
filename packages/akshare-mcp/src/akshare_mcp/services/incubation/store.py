"""Paper order reads and writes shared by ordinary signals and forced exits."""
from __future__ import annotations

from datetime import date
from typing import Optional

from .support import _get_async_db_method, _get_db_acquire


async def orders_for_day(db, strategy_id: str, signal_date: date, list_orders_method) -> list[dict]:
    if list_orders_method is not None:
        existing_orders = await list_orders_method(strategy_id, signal_date)
    else:
        async with db.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM paper_orders WHERE strategy_id=$1 AND signal_date=$2",
                strategy_id, signal_date,
            )
        existing_orders = [dict(row) for row in rows]
    return existing_orders


async def account_has_history(db, strategy_id, account_id, list_orders_method, positions, trade_positions) -> bool:
    paper_order_history: list[dict] = []
    if list_orders_method is not None:
        try:
            paper_order_history = list(await list_orders_method(strategy_id, None, limit=1) or [])
        except TypeError:
            try:
                paper_order_history = list(await list_orders_method(strategy_id, None) or [])
            except TypeError:
                paper_order_history = []
    else:
        acquire = _get_db_acquire(db)
        if acquire is not None:
            async with acquire() as conn:
                rows = await conn.fetch(
                    "SELECT * FROM paper_orders WHERE strategy_id=$1 LIMIT 1",
                    strategy_id,
                )
            paper_order_history = [dict(row) for row in rows]

    paper_trade_history: list[dict] = []
    list_trade_history_method = _get_async_db_method(db, "list_strategy_paper_trades")
    if list_trade_history_method is not None:
        try:
            paper_trade_history = list(
                await list_trade_history_method(strategy_id, account_id=account_id, limit=1) or []
            )
        except TypeError:
            try:
                paper_trade_history = list(await list_trade_history_method(strategy_id, account_id, 1) or [])
            except TypeError:
                try:
                    paper_trade_history = list(await list_trade_history_method(strategy_id) or [])
                except TypeError:
                    paper_trade_history = []
    else:
        acquire = _get_db_acquire(db)
        if acquire is not None:
            async with acquire() as conn:
                rows = await conn.fetch(
                    "SELECT * FROM paper_trades WHERE strategy_id=$1 LIMIT 1",
                    strategy_id,
                )
            paper_trade_history = [dict(row) for row in rows]

    return bool(
        paper_order_history
        or paper_trade_history
        or positions
        or trade_positions
    )


async def trade_positions_for_account(db, strategy_id: str, account_id: str) -> list[dict]:
    list_trade_positions = _get_async_db_method(db, "list_strategy_trade_positions")
    return (
        await list_trade_positions(strategy_id=strategy_id, account_id=account_id, limit=200)
        if list_trade_positions is not None
        else []
    )


async def persist_order(
    db,
    strategy_id: str,
    account_id: str,
    signal_date: date,
    order_style: str,
    *,
    code: str,
    direction: str,
    shares: int,
    price: float,
    source: str,
    signal_id: str,
    position_id: str,
    reason: Optional[str] = None,
) -> Optional[dict]:
    if shares <= 0:
        return None
    order = {
        'account_id': account_id,
        'strategy_id': strategy_id,
        'signal_date': signal_date,
        'source': source,
        'code': code,
        'direction': direction,
        'shares': shares,
        'price': round(float(price), 4),
        'order_type': order_style if direction == 'buy' else 'marketable_limit',
        'status': 'pending',
        'signal_id': signal_id,
        'position_id': position_id,
    }
    if reason:
        order['reason'] = reason
    save_order_method = _get_async_db_method(db, 'save_paper_order')
    if save_order_method is not None:
        return await save_order_method(order)
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO paper_orders
                (account_id, strategy_id, signal_date, source, code, direction, shares, price,
                 order_type, status, signal_id, position_id, created_at, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            RETURNING *
            """,
            account_id,
            strategy_id,
            signal_date,
            source,
            code,
            direction,
            shares,
            round(float(price), 4),
            order.get('order_type') or 'limit',
            'pending',
            signal_id,
            position_id,
        )
    return dict(row)
