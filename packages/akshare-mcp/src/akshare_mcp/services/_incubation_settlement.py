"""模拟盘结算：待成交订单、次日开盘成交、持仓估值与净值快照。"""

from __future__ import annotations

from datetime import date
from typing import Optional


async def bars_between(
    db,
    code: str,
    first_day: date,
    last_day: date,
    *,
    logger,
    bar_day,
) -> Optional[list[dict]]:
    if not hasattr(db, 'get_klines'):
        return None
    try:
        rows = await db.get_klines(code, start_date=str(first_day), end_date=str(last_day))
    except Exception as exc:
        logger.warning("incubation: kline read failed for %s %s..%s: %s: %s", code, first_day, last_day, type(exc).__name__, exc)
        return None
    by_day: dict[date, dict] = {}
    for row in list(rows or []):
        day = bar_day(row)
        if day is not None and first_day <= day <= last_day:
            by_day[day] = dict(row)  # a later row for the same day wins
    return [by_day[day] for day in sorted(by_day)]


async def execution_bar(
    service,
    db,
    code: str,
    signal_date: date,
    settle_date: date,
    *,
    bar_day,
    tradable_bar,
) -> dict:
    bars = await service._bars_between(db, code, signal_date, settle_date)
    if bars is None:
        return {'status': 'unreadable'}
    tradable = [bar for bar in bars if (bar_day(bar) or signal_date) > signal_date and tradable_bar(bar)]
    if not tradable:
        return {'status': 'no_bar'}
    execution_day = bar_day(tradable[0])
    return {
        'status': 'ok',
        'bar': tradable[0],
        'day': execution_day,
        'lag_sessions': service._sessions_after_execution(execution_day, settle_date, tradable),
    }


def sessions_after_execution(
    execution_day: date,
    settle_date: date,
    tradable_bars: list[dict],
    *,
    bar_day,
) -> int:
    return sum(
        1
        for bar in tradable_bars
        if execution_day < (bar_day(bar) or execution_day) <= settle_date
    )


async def mark_on_or_before(
    db,
    code: str,
    settle_date: date,
    *,
    safe_float,
    logger,
    bar_day,
) -> Optional[tuple[float, date]]:
    if not hasattr(db, 'get_klines'):
        return None
    try:
        rows = await db.get_klines(code, end_date=str(settle_date), limit=1)
    except Exception as exc:
        logger.warning("incubation: mark read failed for %s on %s: %s: %s", code, settle_date, type(exc).__name__, exc)
        return None
    for row in reversed(list(rows or [])):
        day = bar_day(row)
        close = safe_float((row or {}).get('close'), 0.0)
        if day is not None and day <= settle_date and close > 0:
            return close, day
    return None


async def list_positions(db, account_id: str, *, get_async_db_method) -> list[dict]:
    method = get_async_db_method(db, 'list_paper_positions')
    if method is not None:
        return await method(account_id)
    async with db.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM paper_positions WHERE account_id = $1 ORDER BY stock_code",
            account_id,
        )
    return [dict(row) for row in rows]


async def save_position(db, position: dict, *, get_async_db_method) -> dict:
    method = get_async_db_method(db, 'save_paper_position')
    if method is not None:
        return await method(position)
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            """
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
                RETURNING *
                """,
            position.get('account_id'),
            position.get('stock_code'),
            position.get('stock_name') or position.get('stock_code') or '',
            int(position.get('quantity') or 0),
            float(position.get('cost_price') or 0.0),
            position.get('current_price'),
            position.get('market_value'),
            position.get('profit_rate'),
        )
    return dict(row)


async def save_trade(db, trade: dict, *, get_async_db_method) -> dict:
    method = get_async_db_method(db, 'save_paper_trade')
    if method is not None:
        return await method(trade)
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            """
                INSERT INTO paper_trades
                    (id, account_id, stock_code, stock_name, trade_type, price, quantity, amount, commission,
                     trade_time, reason, strategy_id, source_order_id, signal_id, position_id, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, CURRENT_TIMESTAMP)
                RETURNING *
                """,
            trade.get('id'),
            trade.get('account_id'),
            trade.get('stock_code'),
            trade.get('stock_name') or trade.get('stock_code') or '',
            trade.get('trade_type'),
            float(trade.get('price') or 0.0),
            int(trade.get('quantity') or 0),
            float(trade.get('amount') or 0.0),
            float(trade.get('commission') or 0.0),
            trade.get('trade_time'),
            trade.get('reason'),
            trade.get('strategy_id'),
            trade.get('source_order_id'),
            trade.get('signal_id'),
            trade.get('position_id'),
        )
    return dict(row)


async def update_order(
    db,
    order_id: int,
    updates: dict,
    *,
    get_async_db_method,
) -> Optional[dict]:
    method = get_async_db_method(db, 'update_paper_order')
    if method is not None:
        return await method(order_id, updates)
    async with db.acquire() as conn:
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
            updates.get('price'),
            updates.get('shares'),
            updates.get('status'),
            updates.get('commission'),
            updates.get('reason'),
            updates.get('filled_at'),
            updates.get('signal_id'),
            updates.get('position_id'),
        )
    return dict(row) if row else None


async def save_nav_snapshot(
    service,
    db,
    account: dict,
    nav_date: date,
    cash: float,
    market_value: float,
    *,
    get_async_db_method,
    default_capital: float,
) -> dict:
    account_id = account['id']
    total_value = round(cash + market_value, 4)
    nav_rows_method = get_async_db_method(db, 'get_paper_nav_rows')
    rows = await nav_rows_method(account_id, limit=2) if nav_rows_method is not None else []
    prev = next((row for row in rows if str(row.get('nav_date')) != str(nav_date)), None)
    prev_total_value = (prev or {}).get('total_value')
    if prev_total_value is None:
        prev_total_value = account.get('initial_capital')
    if prev_total_value is None:
        prev_total_value = total_value
    if prev_total_value is None:
        prev_total_value = default_capital
    prev_total = float(prev_total_value)
    daily_return = ((total_value - prev_total) / prev_total) if prev_total > 0 else None
    snapshot = {
        'account_id': account_id,
        'nav_date': nav_date,
        'total_value': total_value,
        'cash': round(cash, 4),
        'market_value': round(market_value, 4),
        'daily_return': round(daily_return, 6) if daily_return is not None else None,
    }
    save_nav_method = get_async_db_method(db, 'save_paper_nav')
    if save_nav_method is not None:
        await save_nav_method(snapshot)
    else:
        async with db.acquire() as conn:
            await conn.execute(
                """
                    INSERT INTO paper_nav (account_id, nav_date, total_value, cash, market_value, daily_return, created_at)
                    VALUES ($1, $2, $3, $4, $5, $6, CURRENT_TIMESTAMP)
                    ON CONFLICT (account_id, nav_date) DO UPDATE
                    SET total_value=$3, cash=$4, market_value=$5, daily_return=$6
                    """,
                snapshot['account_id'], snapshot['nav_date'], snapshot['total_value'], snapshot['cash'], snapshot['market_value'], snapshot['daily_return'],
            )
    updated_account = await service._save_strategy_account(db, {
        **account,
        'current_capital': round(cash, 4),
        'total_value': total_value,
    })
    return {'snapshot': snapshot, 'account': updated_account}


async def list_settleable_orders(
    db,
    *,
    strategy_id: str,
    account_id: str,
    signal_date: date,
    logger,
    get_async_db_method,
    get_db_acquire,
) -> list[dict]:
    acquire = get_db_acquire(db)
    if acquire is not None:
        async with acquire() as conn:
            rows = await conn.fetch(
                """
                    SELECT *
                    FROM paper_orders
                    WHERE strategy_id=$1
                      AND account_id=$2
                      AND status IN ('pending', 'submitted')
                      AND (signal_date IS NULL OR signal_date <= $3)
                    ORDER BY signal_date ASC, created_at ASC, id ASC
                    LIMIT 500
                    """,
                strategy_id,
                account_id,
                signal_date,
            )
        return [dict(row) for row in rows]

    list_orders_method = get_async_db_method(db, 'list_strategy_paper_orders')
    if list_orders_method is None:
        return []
    rows_by_key: dict[str, dict] = {}
    for status in ('pending', 'submitted'):
        try:
            rows = await list_orders_method(strategy_id, status=status, limit=500)
        except TypeError:
            rows = await list_orders_method(strategy_id, signal_date)
        for row in list(rows or []):
            item = dict(row or {})
            order_account_id = str(item.get('account_id') or '').strip()
            if order_account_id and order_account_id != account_id:
                continue
            raw_signal_date = item.get('signal_date')
            if raw_signal_date is not None:
                try:
                    if str(raw_signal_date)[:10] > str(signal_date):
                        continue
                except Exception as _swallowed:
                    logger.warning("packages/akshare-mcp/src/akshare_mcp/services/incubation.py:1173: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                    continue
            if str(item.get('status') or 'pending') not in {'pending', 'submitted'}:
                continue
            rows_by_key[str(item.get('id') or len(rows_by_key))] = item
    return sorted(
        rows_by_key.values(),
        key=lambda item: (
            str(item.get('signal_date') or ''),
            str(item.get('created_at') or ''),
            str(item.get('id') or ''),
        ),
    )


async def carried_pending_keys(
    service,
    db,
    *,
    strategy_id: str,
    account_id: str,
    signal_date: date,
    as_day,
) -> set[tuple]:
    rows = await service._list_settleable_orders(
        db,
        strategy_id=strategy_id,
        account_id=account_id,
        signal_date=signal_date,
    )
    return {
        (row.get('code'), str(row.get('direction') or '').strip().lower())
        for row in rows
        if as_day(row.get('signal_date')) != as_day(signal_date)
    }


async def settle_orders(service, db, strategy, signal_date, **options):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    if isinstance(db, SQLiteAdapter):
        # Nested acquire() returns the same task-owned handle on this adapter.
        async with db.acquire() as conn:
            async with conn.transaction():
                return await _settle_orders(service, db, strategy, signal_date, **options)
    return await _settle_orders(service, db, strategy, signal_date, **options)


async def _settle_orders(
    service,
    db,
    strategy: dict,
    signal_date: Optional[date],
    *,
    safe_float,
    default_capital: float,
    as_day,
    pending_market_data: str,
    execution_window_missed: str,
    max_execution_lag_sessions,
    record_trade_audit_fill,
    new_uuid,
) -> dict:
    session_source = 'caller'
    if signal_date is None:
        from aiask_quant_core.market_session import resolve_session_date

        session = await resolve_session_date(db)
        signal_date, session_source = session['date'], session['source']
    settle_date = as_day(signal_date)
    if settle_date is None:
        raise ValueError(f"settle_orders needs a settlement date, got {signal_date!r}")
    signal_date = settle_date
    ensure = await service.ensure_account(db, strategy)
    account = ensure['account']
    account_id = account['id']
    executable = await service._list_settleable_orders(
        db,
        strategy_id=strategy['id'],
        account_id=account_id,
        signal_date=settle_date,
    )
    positions = {str(item.get('stock_code') or ''): dict(item) for item in await service._list_positions(db, account_id)}
    cash = safe_float(
        account.get('current_capital')
        if account.get('current_capital') is not None
        else account.get('initial_capital'),
        default_capital,
    )
    filled = []
    rejected = []
    expired = []
    deferred: list[dict] = []
    max_lag = max_execution_lag_sessions()

    for order in executable:
        code = str(order.get('code') or '').strip()
        direction = str(order.get('direction') or '').strip().lower()
        shares = int(order.get('shares') or 0)
        decided_on = as_day(order.get('signal_date'))
        if not code or shares <= 0 or direction not in {'buy', 'sell'} or decided_on is None:
            # An order with no decision day has no next session to execute in.
            rejected.append(await service._update_order(db, order['id'], {'status': 'rejected', 'reason': 'invalid_order'}))
            continue
        execution = await service._execution_bar(db, code, decided_on, settle_date)
        if execution['status'] != 'ok':
            # Preserve the domain reason (e.g. a sell exit signal) and
            # persist this independent pending state as the stable reason
            # code required by downstream order inspection.
            await service._update_order(db, order['id'], {'status': 'pending', 'reason': pending_market_data})
            deferred.append({
                'order_id': order.get('id'),
                'code': code,
                'signal_date': decided_on.isoformat(),
                'reason': pending_market_data,
                'detail': (
                    'kline_unreadable' if execution['status'] == 'unreadable'
                    else 'awaiting_next_session' if decided_on >= settle_date
                    else 'no_bar_after_signal'
                ),
            })
            continue
        if execution['lag_sessions'] > max_lag:
            expired.append(await service._update_order(db, order['id'], {'status': 'expired', 'reason': execution_window_missed}))
            continue
        execution_day = execution['day']
        execution_ts = service._session_open_timestamp(execution_day)
        exec_price = safe_float(execution['bar'].get('open'), 0.0)
        if str(order.get('order_type') or '').lower() in {'limit', 'marketable_limit'}:
            limit = safe_float(order.get('price'), 0.0)
            if not 0 < limit < float('inf'):
                rejected.append(await service._update_order(db, order['id'], {
                    'status': 'rejected', 'reason': 'invalid_limit_price'}))
                continue
            if (direction == 'buy' and exec_price > limit) or (direction == 'sell' and exec_price < limit):
                expired.append(await service._update_order(db, order['id'], {
                    'status': 'expired', 'reason': 'limit_not_marketable_at_open'}))
                continue
        day_close = safe_float(execution['bar'].get('close'), 0.0) or exec_price
        commission = round(exec_price * shares * 0.0003, 4)
        position = dict(positions.get(code) or {})
        current_qty = int(position.get('quantity') or 0)
        if direction == 'buy':
            amount = round(exec_price * shares, 4)
            total_cost = amount + commission
            if cash + 1e-9 < total_cost:
                rejected.append(await service._update_order(db, order['id'], {'status': 'rejected', 'reason': 'insufficient_cash', 'price': round(exec_price, 4), 'commission': commission}))
                continue
            cash = round(cash - total_cost, 4)
            new_qty = current_qty + shares
            avg_cost = float(position.get('cost_price') or 0.0)
            new_cost = ((avg_cost * current_qty) + amount) / max(new_qty, 1)
            latest_price = day_close  # marked at the execution bar; re-marked at T below
            market_value = round(latest_price * new_qty, 4)
            positions[code] = await service._save_position(db, {
                'account_id': account_id,
                'stock_code': code,
                'stock_name': position.get('stock_name') or code,
                'quantity': new_qty,
                'cost_price': round(new_cost, 6),
                'current_price': round(latest_price, 4),
                'market_value': market_value,
                'profit_rate': round(((latest_price - new_cost) / new_cost), 6) if new_cost > 0 else 0.0,
            })
        else:
            if current_qty < shares:
                rejected.append(await service._update_order(db, order['id'], {'status': 'rejected', 'reason': 'insufficient_position', 'price': round(exec_price, 4)}))
                continue
            amount = round(exec_price * shares, 4)
            cash = round(cash + amount - commission, 4)
            new_qty = current_qty - shares
            avg_cost = float(position.get('cost_price') or 0.0)
            latest_price = day_close  # marked at the execution bar; re-marked at T below
            market_value = round(latest_price * new_qty, 4)
            positions[code] = await service._save_position(db, {
                'account_id': account_id,
                'stock_code': code,
                'stock_name': position.get('stock_name') or code,
                'quantity': new_qty,
                'cost_price': round(avg_cost, 6),
                'current_price': round(latest_price, 4),
                'market_value': market_value,
                'profit_rate': round(((latest_price - avg_cost) / avg_cost), 6) if avg_cost > 0 else 0.0,
            })
        trade = await service._save_trade(db, {
            'id': f"ptr_{new_uuid().hex[:10]}",
            'account_id': account_id,
            'stock_code': code,
            'stock_name': (positions.get(code) or {}).get('stock_name') or code,
            'trade_type': direction,
            'price': round(exec_price, 4),
            'quantity': shares,
            'amount': amount,
            'commission': commission,
            'trade_time': execution_ts,
            'reason': order.get('reason') or order.get('source') or 'strategy_signal',
            'strategy_id': strategy['id'],
            'source_order_id': str(order.get('id')),
            'signal_id': order.get('signal_id'),
            'position_id': order.get('position_id'),
        })
        updated_order = await service._update_order(db, order['id'], {
            'status': 'filled',
            'price': round(exec_price, 4),
            'commission': commission,
            'filled_at': execution_ts,
            'signal_id': order.get('signal_id'),
            'position_id': order.get('position_id'),
        })
        await record_trade_audit_fill(db, updated_order or order, trade)
        filled.append({'order': updated_order, 'trade': trade})

    market_value = 0.0
    marks: dict[str, dict] = {}
    stale_mark_codes: list[str] = []
    unmarked_codes: list[str] = []
    for code, position in list(positions.items()):
        qty = int(position.get('quantity') or 0)
        if qty <= 0:
            continue
        mark = await service._mark_on_or_before(db, code, settle_date)
        if mark is None:
            # No bar on or before T: keep the stored mark and say so,
            # rather than reach for a bar after T.
            latest_price = float(position.get('current_price') or position.get('cost_price') or 0.0)
            unmarked_codes.append(code)
            marks[code] = {'price': round(latest_price, 4), 'date': None, 'source': 'stored_mark'}
        else:
            latest_price, mark_day = mark
            if mark_day < settle_date:
                stale_mark_codes.append(code)
            marks[code] = {'price': round(latest_price, 4), 'date': mark_day.isoformat(), 'source': 'kline_1d'}
        avg_cost = float(position.get('cost_price') or 0.0)
        market_value += latest_price * qty
        positions[code] = await service._save_position(db, {
            **position,
            'account_id': account_id,
            'stock_code': code,
            'current_price': round(latest_price, 4),
            'market_value': round(latest_price * qty, 4),
            'profit_rate': round(((latest_price - avg_cost) / avg_cost), 6) if avg_cost > 0 else 0.0,
        })

    deferred_counts: dict[str, int] = {}
    deferred_detail_counts: dict[str, int] = {}
    for item in deferred:
        deferred_counts[item['reason']] = deferred_counts.get(item['reason'], 0) + 1
        deferred_detail_counts[item['detail']] = deferred_detail_counts.get(item['detail'], 0) + 1
    expired_count = len([item for item in expired if item])

    nav_unmeasured_codes = sorted(set(stale_mark_codes + unmarked_codes))
    nav_reason_code = "position_mark_not_current" if nav_unmeasured_codes else None
    if nav_reason_code:
        # Keep known cash in sync after any fills, but do not persist a
        # fabricated total NAV assembled from stale or absent marks.
        account = await service._save_strategy_account(db, {
            **account,
            "current_capital": round(cash, 4),
        })
        nav_result = {"snapshot": None, "account": account}
    else:
        nav_result = await service._save_nav_snapshot(db, account, settle_date, cash, market_value)
    if filled or rejected or expired:
        await service._record_domain_event(
            db,
            strategy['id'],
            'incubation.orders_settled',
            {
                'account_id': account_id,
                'signal_date': str(settle_date),
                'filled_count': len(filled),
                'rejected_count': len([item for item in rejected if item]),
                'expired_count': expired_count,
                'deferred_counts': deferred_counts,
                'nav': nav_result['snapshot'],
                'nav_reason_code': nav_reason_code,
            },
            correlation_id=str(settle_date),
            severity='warning' if (rejected or expired) else 'info',
        )
    await service._record_domain_event(
        db,
        strategy['id'],
        'incubation.nav_recorded' if nav_result['snapshot'] else 'incubation.nav_unmeasurable',
        {
            'account_id': account_id,
            'signal_date': str(settle_date),
            'nav': nav_result['snapshot'],
            'reason_code': nav_reason_code,
            'stale_mark_codes': stale_mark_codes,
            'unmarked_codes': unmarked_codes,
        },
        correlation_id=str(settle_date),
        severity='warning' if nav_reason_code else 'info',
    )
    return {
        'strategy_id': strategy['id'],
        'account_id': account_id,
        'settle_date': settle_date.isoformat(),
        'session_source': session_source,
        'filled_count': len(filled),
        'rejected_count': len([item for item in rejected if item]),
        'expired_count': expired_count,
        'deferred_counts': deferred_counts,
        'deferred_detail_counts': deferred_detail_counts,
        'deferred': deferred,
        'marks': marks,
        'stale_mark_codes': stale_mark_codes,
        'unmarked_codes': unmarked_codes,
        'nav_status': 'recorded' if nav_result['snapshot'] else 'unmeasurable',
        'nav_reason_code': nav_reason_code,
        'nav_snapshot': nav_result['snapshot'],
        'cash': nav_result['snapshot']['cash'] if nav_result['snapshot'] else round(cash, 4),
        'market_value': nav_result['snapshot']['market_value'] if nav_result['snapshot'] else None,
    }
