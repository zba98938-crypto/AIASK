"""Close only the requested holdings, respecting already fulfilled or pending exits."""
from __future__ import annotations

import logging
from datetime import date

from .orders import OrderHooks
from .policy import order_price
from .store import orders_for_day, trade_positions_for_account
from .support import _build_signal_id, _get_async_db_method, _safe_float, _save_trade_position_seed

logger = logging.getLogger(__name__)


async def _reconcile_holdings(service, db, strategy, account_id, codes):
    positions = {
        str(item.get('stock_code') or '').strip(): dict(item)
        for item in await service._list_positions(db, account_id)
        if int(item.get('quantity') or 0) > 0
    }
    allowed_codes = {
        str(code or '').strip()
        for code in list(codes or [])
        if str(code or '').strip()
    }
    reconciled_before_close = False
    if allowed_codes and not allowed_codes.issubset(set(positions.keys())):
        try:
            from ..execution import paper
            reconcile = await paper.reconcile_account_state(
                db,
                account_id,
                refresh_prices=False,
                force=True,
            )
            reconciled_before_close = bool((reconcile or {}).get('reconciled'))
            positions = {
                str(item.get('stock_code') or '').strip(): dict(item)
                for item in await service._list_positions(db, account_id)
                if int(item.get('quantity') or 0) > 0
            }
        except Exception as exc:
            logger.debug(
                "StrategyIncubationService: reconcile before force close failed for %s/%s: %s",
                strategy.get('id'),
                account_id,
                exc,
            )
    if allowed_codes:
        positions = {
            code: position
            for code, position in positions.items()
            if code in allowed_codes
        }
    return positions, allowed_codes, reconciled_before_close


async def _existing_exit_keys(service, db, strategy, account_id, signal_date, selected_positions):
    list_orders = _get_async_db_method(db, "list_strategy_paper_orders")
    existing_orders = await orders_for_day(db, strategy["id"], signal_date, list_orders)
    # An exit-signal decision names concrete positions. A cancelled
    # order, or a sale in another account, cannot fulfill that decision.
    existing_keys = {
        (row.get('code'), row.get('direction'))
        for row in existing_orders
        if selected_positions is None or (
            row.get('account_id') in (None, account_id)
            and row.get('status') not in {'cancelled', 'canceled', 'rejected', 'expired', 'failed'}
            and (row.get('status') != 'filled' or not row.get('position_id')
                 or str(row['position_id']) in selected_positions)
        )
    }
    existing_keys |= await service._carried_pending_keys(
        db, strategy_id=strategy['id'], account_id=account_id, signal_date=signal_date,
    )
    return existing_keys


async def _selected_trades(db, strategy_id, account_id, selected_positions):
    trade_positions = await trade_positions_for_account(db, strategy_id, account_id)
    open_trade_positions: dict[str, dict] = {}
    for row in list(trade_positions or []):
        item = dict(row or {})
        code = str(item.get("code") or "").strip()
        status = str(item.get("status") or "").strip().lower()
        if selected_positions is not None and (
            status != "open" or str(item.get("position_id")) not in selected_positions
        ):
            continue
        if code and status in {"pending_entry", "open"}:
            open_trade_positions[code] = item
    return open_trade_positions


async def _insert_forced_exit(db, order: dict) -> dict | None:
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO paper_orders
                (account_id, strategy_id, signal_date, source, code, direction, shares, price,
                 order_type, status, signal_id, position_id, reason, created_at, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8,
                    $9, $10, $11, $12, $13, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            RETURNING *
            """,
            order["account_id"], order["strategy_id"], order["signal_date"], order["source"],
            order["code"], order["direction"], order["shares"], order["price"], order["order_type"],
            order["status"], order["signal_id"], order["position_id"], order["reason"],
        )
    return dict(row) if row else None


async def _close_holdings(
    service, db, strategy, account_id, signal_date, positions, existing_keys, selected_positions,
    open_trade_positions, order_style, max_slippage_bps, hooks, reason, source,
):
    created = []
    skipped = 0
    save_order_method = _get_async_db_method(db, 'save_paper_order')

    for code, position in list(positions.items()):
        if selected_positions is not None and code not in open_trade_positions:
            # The holding may have changed since the candidate query.
            skipped += 1
            continue
        if (code, 'sell') in existing_keys:
            skipped += 1
            continue
        shares = int(position.get('quantity') or 0)
        if shares <= 0:
            skipped += 1
            continue
        latest_price = await service._price_on_or_before(db, code, signal_date)
        if latest_price is None or latest_price <= 0:
            skipped += 1
            continue
        open_position = dict(open_trade_positions.get(code) or {})
        signal_id = _build_signal_id(
            strategy['id'],
            {'reason': reason, 'forced_exit': True},
            signal_date,
            code,
            'sell',
        )
        position_id = str(
            (open_position or {}).get('position_id')
            or hooks.position_id(strategy['id'], account_id, code, signal_id)
        )
        order = {
            'account_id': account_id,
            'strategy_id': strategy['id'],
            'signal_date': signal_date,
            'source': source,
            'code': code,
            'direction': 'sell',
            'shares': shares,
            'price': order_price(latest_price, "sell", order_style, max_slippage_bps),
            'order_type': 'marketable_limit',
            'status': 'pending',
            'signal_id': signal_id,
            'position_id': position_id,
            'reason': reason,
        }
        if save_order_method is not None:
            saved_order = await save_order_method(order)
        else:
            saved_order = await _insert_forced_exit(db, order)
        if not saved_order:
            skipped += 1
            continue
        created.append(saved_order)
        await hooks.persist_runtime(
            db,
            strategy,
            signal_id=signal_id,
            position_id=position_id,
            account_id=account_id,
            signal_date=signal_date,
            code=code,
            reason=reason,
        )
        await _save_trade_position_seed(
            db,
            {
                'position_id': position_id,
                'strategy_id': strategy['id'],
                'account_id': account_id,
                'signal_id': signal_id,
                'code': code,
                'direction': 'long',
                'status': 'pending_exit',
                'entry_order_id': (open_position or {}).get('entry_order_id'),
                'exit_order_id': str(saved_order.get('id')) if saved_order else None,
                'opened_at': (open_position or {}).get('opened_at') or service._execution_timestamp(signal_date),
                'last_trade_time': (open_position or {}).get('last_trade_time') or service._execution_timestamp(signal_date),
            },
        )
        existing_keys.add((code, 'sell'))
    return created, skipped


async def close_positions(
    service, db, strategy: dict, signal_date: date, account_id: str, runtime_playbook: dict, hooks: OrderHooks,
    *, reason: str, source: str, codes, position_ids,
) -> dict:
    entry_policy = dict(runtime_playbook.get("entry_policy") or {})
    order_style = str(entry_policy.get("order_style") or "marketable_limit").strip().lower() or "marketable_limit"
    max_slippage_bps = max(0.0, _safe_float(entry_policy.get("max_slippage_bps"), 0.0))
    selected_positions = None if position_ids is None else {str(item) for item in position_ids}
    existing_keys = await _existing_exit_keys(service, db, strategy, account_id, signal_date, selected_positions)
    positions, allowed_codes, reconciled_before_close = await _reconcile_holdings(
        service, db, strategy, account_id, codes
    )
    open_trade_positions = await _selected_trades(db, strategy["id"], account_id, selected_positions)
    created, skipped = await _close_holdings(
        service, db, strategy, account_id, signal_date, positions, existing_keys, selected_positions,
        open_trade_positions, order_style, max_slippage_bps, hooks, reason, source,
    )
    if created or skipped:
        await service._record_domain_event(
            db,
            strategy['id'],
            'incubation.replay_window_force_close',
            {
                'account_id': account_id,
                'signal_date': str(signal_date),
                'created_count': len(created),
                'skipped_count': skipped,
                'reason': reason,
                'requested_codes': sorted(allowed_codes),
                'reconciled_before_close': reconciled_before_close,
                'codes': [item.get('code') for item in created if item.get('code')],
            },
            correlation_id=f"{signal_date}:force_close",
            severity='warning' if created else 'info',
        )

    return {
        'strategy_id': strategy['id'],
        'account_id': account_id,
        'created_count': len(created),
        'skipped_count': skipped,
        'requested_codes': sorted(allowed_codes),
        'reconciled_before_close': reconciled_before_close,
        'orders': created,
        'reason': reason,
    }
