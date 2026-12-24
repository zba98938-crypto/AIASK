"""Ledger writes shared by execution and factory replays on a borrowed handle.

Execution supplies normalized values and needs no result row. Replay preserves
nullable input fields and consumes the row returned by the same upsert.
"""

from __future__ import annotations

import json
from typing import Any


async def write_position(conn: Any, payload: dict, *, returning: bool) -> dict | None:
    sql = """
    INSERT INTO strategy_trade_positions
        (position_id, strategy_id, account_id, signal_id, code, direction, status,
         entry_order_id, exit_order_id, entry_trade_id, exit_trade_id,
         entry_shares, exit_shares, remaining_shares,
         entry_amount, exit_amount, entry_commission, exit_commission,
         realized_pnl, realized_return, pnl_conversion_efficiency,
         execution_conversion_efficiency, trade_expectancy, audit_eligible,
         opened_at, closed_at, last_trade_time,
         entry_ts, exit_ts, entry_avg_price, exit_avg_price, gross_qty,
         gross_return, net_return, gross_pnl, net_pnl, hold_days, exit_reason,
         mfe, mae, price_path_audit_status, created_at, updated_at)
    VALUES ($1, $2, $3, $4, $5, $6, $7,
            $8, $9, $10, $11,
            $12, $13, $14,
            $15, $16, $17, $18,
            $19, $20, $21,
            $22, $23, $24,
            $25, $26, $27,
            $28, $29, $30, $31, $32,
            $33, $34, $35, $36, $37, $38,
            $39, $40, $41, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
    ON CONFLICT (position_id) DO UPDATE SET
        strategy_id = COALESCE(EXCLUDED.strategy_id, strategy_trade_positions.strategy_id),
        account_id = COALESCE(EXCLUDED.account_id, strategy_trade_positions.account_id),
        signal_id = COALESCE(EXCLUDED.signal_id, strategy_trade_positions.signal_id),
        code = COALESCE(EXCLUDED.code, strategy_trade_positions.code),
        direction = COALESCE(EXCLUDED.direction, strategy_trade_positions.direction),
        status = EXCLUDED.status,
        entry_order_id = EXCLUDED.entry_order_id,
        exit_order_id = EXCLUDED.exit_order_id,
        entry_trade_id = EXCLUDED.entry_trade_id,
        exit_trade_id = EXCLUDED.exit_trade_id,
        entry_shares = EXCLUDED.entry_shares,
        exit_shares = EXCLUDED.exit_shares,
        remaining_shares = EXCLUDED.remaining_shares,
        entry_amount = EXCLUDED.entry_amount,
        exit_amount = EXCLUDED.exit_amount,
        entry_commission = EXCLUDED.entry_commission,
        exit_commission = EXCLUDED.exit_commission,
        realized_pnl = EXCLUDED.realized_pnl,
        realized_return = EXCLUDED.realized_return,
        pnl_conversion_efficiency = EXCLUDED.pnl_conversion_efficiency,
        execution_conversion_efficiency = EXCLUDED.execution_conversion_efficiency,
        trade_expectancy = EXCLUDED.trade_expectancy,
        audit_eligible = EXCLUDED.audit_eligible,
        opened_at = EXCLUDED.opened_at,
        closed_at = EXCLUDED.closed_at,
        last_trade_time = EXCLUDED.last_trade_time,
        entry_ts = EXCLUDED.entry_ts,
        exit_ts = EXCLUDED.exit_ts,
        entry_avg_price = EXCLUDED.entry_avg_price,
        exit_avg_price = EXCLUDED.exit_avg_price,
        gross_qty = EXCLUDED.gross_qty,
        gross_return = EXCLUDED.gross_return,
        net_return = EXCLUDED.net_return,
        gross_pnl = EXCLUDED.gross_pnl,
        net_pnl = EXCLUDED.net_pnl,
        hold_days = EXCLUDED.hold_days,
        exit_reason = EXCLUDED.exit_reason,
        mfe = EXCLUDED.mfe,
        mae = EXCLUDED.mae,
        price_path_audit_status = EXCLUDED.price_path_audit_status,
        updated_at = CURRENT_TIMESTAMP
    """
    args = (
        str(payload.get("position_id") or ""),
        payload.get("strategy_id"),
        payload.get("account_id"),
        payload.get("signal_id"),
        payload.get("code"),
        payload.get("direction") or "long",
        payload.get("status") or "pending_entry",
        payload.get("entry_order_id"),
        payload.get("exit_order_id"),
        payload.get("entry_trade_id"),
        payload.get("exit_trade_id"),
        payload.get("entry_shares"),
        payload.get("exit_shares"),
        payload.get("remaining_shares"),
        payload.get("entry_amount"),
        payload.get("exit_amount"),
        payload.get("entry_commission"),
        payload.get("exit_commission"),
        payload.get("realized_pnl"),
        payload.get("realized_return"),
        payload.get("pnl_conversion_efficiency"),
        payload.get("execution_conversion_efficiency"),
        payload.get("trade_expectancy"),
        payload.get("audit_eligible"),
        payload.get("opened_at"),
        payload.get("closed_at"),
        payload.get("last_trade_time"),
        payload.get("entry_ts"),
        payload.get("exit_ts"),
        payload.get("entry_avg_price"),
        payload.get("exit_avg_price"),
        payload.get("gross_qty"),
        payload.get("gross_return"),
        payload.get("net_return"),
        payload.get("gross_pnl"),
        payload.get("net_pnl"),
        payload.get("hold_days"),
        payload.get("exit_reason"),
        payload.get("mfe"),
        payload.get("mae"),
        payload.get("price_path_audit_status"),
    )
    if returning:
        row = await conn.fetchrow(sql + " RETURNING *", *args)
        return dict(row)
    await conn.execute(sql, *args)
    return None


async def write_fill(conn: Any, payload: dict, *, returning: bool) -> dict | None:
    sql = """
    INSERT INTO strategy_trade_position_fills
        (fill_id, position_id, trade_id, order_id, signal_id, strategy_id, account_id, code,
         fill_side, quantity, price, amount, commission, trade_time, payload, created_at)
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8,
            $9, $10, $11, $12, $13, $14, $15, CURRENT_TIMESTAMP)
    ON CONFLICT (trade_id) DO UPDATE SET
        position_id = COALESCE(EXCLUDED.position_id, strategy_trade_position_fills.position_id),
        order_id = COALESCE(EXCLUDED.order_id, strategy_trade_position_fills.order_id),
        signal_id = COALESCE(EXCLUDED.signal_id, strategy_trade_position_fills.signal_id),
        strategy_id = COALESCE(EXCLUDED.strategy_id, strategy_trade_position_fills.strategy_id),
        account_id = COALESCE(EXCLUDED.account_id, strategy_trade_position_fills.account_id),
        code = COALESCE(EXCLUDED.code, strategy_trade_position_fills.code),
        fill_side = COALESCE(EXCLUDED.fill_side, strategy_trade_position_fills.fill_side),
        quantity = COALESCE(EXCLUDED.quantity, strategy_trade_position_fills.quantity),
        price = COALESCE(EXCLUDED.price, strategy_trade_position_fills.price),
        amount = COALESCE(EXCLUDED.amount, strategy_trade_position_fills.amount),
        commission = COALESCE(EXCLUDED.commission, strategy_trade_position_fills.commission),
        trade_time = COALESCE(EXCLUDED.trade_time, strategy_trade_position_fills.trade_time),
        payload = COALESCE(EXCLUDED.payload, strategy_trade_position_fills.payload)
    """
    args = (
        str(payload.get("fill_id") or ""),
        payload.get("position_id"),
        payload.get("trade_id"),
        payload.get("order_id"),
        payload.get("signal_id"),
        payload.get("strategy_id"),
        payload.get("account_id"),
        payload.get("code"),
        payload.get("fill_side"),
        payload.get("quantity"),
        payload.get("price"),
        payload.get("amount"),
        payload.get("commission"),
        payload.get("trade_time"),
        json.dumps(payload.get("payload") or {}, ensure_ascii=False, default=str),
    )
    if returning:
        row = await conn.fetchrow(sql + " RETURNING *", *args)
        return dict(row)
    await conn.execute(sql, *args)
    return None
