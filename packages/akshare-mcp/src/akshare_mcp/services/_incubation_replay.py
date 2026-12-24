"""孵化历史回放：交易日选择、逐日处理、窗口收尾与验收汇总。"""

from __future__ import annotations

from datetime import date
from typing import Optional


async def resolve_replay_dates(
    db,
    strategy: dict,
    *,
    start_date: Optional[date],
    end_date: Optional[date],
    include_market_days: bool,
    max_dates: int,
    logger,
    resolve_strategy_target_codes,
    date_type,
) -> list[date]:
    strategy_id = str(strategy.get('id') or '').strip()
    if not strategy_id:
        return []

    from aiask_quant_core.market_session import resolve_session_date

    market_session_end = (await resolve_session_date(db))["date"]

    resolved_start = start_date
    resolved_end = end_date
    signal_rows = await db.get_signals(
        strategy_id,
        start_date=start_date,
        end_date=end_date,
        limit=max(1000, int(max_dates or 1500) * 20),
    )
    signal_dates = sorted(
        {
            item.get('signal_date')
            for item in list(signal_rows or [])
            if isinstance(item.get('signal_date'), date_type)
        }
    )
    if resolved_start is None:
        resolved_start = signal_dates[0] if signal_dates else market_session_end
    if resolved_end is None:
        resolved_end = market_session_end
    if resolved_end < resolved_start:
        return []

    replay_dates: set[date] = set(signal_dates)
    if include_market_days and hasattr(db, 'get_klines'):
        candidate_codes = list(resolve_strategy_target_codes(strategy))
        if not candidate_codes:
            candidate_codes = list(
                {
                    str(item.get('code') or '').strip()
                    for item in list(signal_rows or [])
                    if str(item.get('code') or '').strip()
                }
            )
        for code in candidate_codes[:3]:
            try:
                klines = await db.get_klines(
                    code,
                    start_date=str(resolved_start),
                    end_date=str(resolved_end),
                )
            except Exception as exc:
                logger.warning(
                    'StrategyIncubationService._resolve_replay_dates kline lookup failed for %s/%s: %s',
                    strategy_id,
                    code,
                    exc,
                )
                continue
            kline_dates = []
            for row in list(klines or []):
                trade_date = row.get('date')
                if isinstance(trade_date, str):
                    try:
                        trade_date = date_type.fromisoformat(trade_date[:10])
                    except Exception:
                        trade_date = None
                if isinstance(trade_date, date_type):
                    kline_dates.append(trade_date)
            if kline_dates:
                replay_dates.update(kline_dates)
                break

    ordered = sorted(
        trade_date
        for trade_date in replay_dates
        if isinstance(trade_date, date_type) and resolved_start <= trade_date <= resolved_end
    )
    if max_dates and len(ordered) > int(max_dates):
        ordered = ordered[-int(max_dates):]
    return ordered


async def replay_strategy_history(
    service,
    db,
    strategy: dict,
    *,
    start_date: Optional[date],
    end_date: Optional[date],
    include_market_days: bool,
    max_dates: int,
    force_close_open_positions: bool,
    run_acceptance: bool,
) -> dict:
    strategy_id = str(strategy.get('id') or '').strip()
    replay_dates = await service._resolve_replay_dates(
        db,
        strategy,
        start_date=start_date,
        end_date=end_date,
        include_market_days=include_market_days,
        max_dates=max_dates,
    )
    replayed_days = 0
    orders_created = 0
    orders_filled = 0
    rejected_orders = 0
    metrics_recorded = 0
    non_empty_days = 0
    last_day_result = None
    daily_results: list[dict] = []

    for replay_date in replay_dates:
        day_result = await service.process_strategies(
            db,
            [strategy],
            signal_date=replay_date,
        )
        replayed_days += 1
        orders_created += int(day_result.get('orders_created') or 0)
        orders_filled += int(day_result.get('orders_filled') or 0)
        rejected_orders += int(day_result.get('rejected_orders') or 0)
        metrics_recorded += int(day_result.get('metrics_recorded') or 0)
        if any(
            int(day_result.get(key) or 0) > 0
            for key in ('orders_created', 'orders_filled', 'rejected_orders')
        ):
            non_empty_days += 1
        daily_results.append(
            {
                'signal_date': str(replay_date),
                'orders_created': int(day_result.get('orders_created') or 0),
                'orders_filled': int(day_result.get('orders_filled') or 0),
                'rejected_orders': int(day_result.get('rejected_orders') or 0),
                'metrics_recorded': int(day_result.get('metrics_recorded') or 0),
            }
        )
        last_day_result = day_result

    if force_close_open_positions and replay_dates:
        close_result = await service.force_close_open_positions(
            db,
            strategy,
            replay_dates[-1],
        )
        created_count = int(close_result.get('created_count') or 0)
        if created_count > 0:
            settle_result = await service.settle_orders(db, strategy, replay_dates[-1])
            metric = await service.record_metrics(db, strategy, replay_dates[-1])
            orders_created += created_count
            orders_filled += int(settle_result.get('filled_count') or 0)
            rejected_orders += int(settle_result.get('rejected_count') or 0)
            metrics_recorded += 1 if metric else 0
            non_empty_days += 1
            last_day_result = {
                'count': 1,
                'accounts_bound': 0,
                'orders_created': created_count,
                'orders_filled': int(settle_result.get('filled_count') or 0),
                'rejected_orders': int(settle_result.get('rejected_count') or 0),
                'nav_snapshots': 1 if settle_result.get('nav_snapshot') else 0,
                'metrics_recorded': 1 if metric else 0,
                'items': [
                    {
                        'strategy_id': strategy.get('id'),
                        'forced_window_close': True,
                        'reason': close_result.get('reason'),
                        'orders_created': created_count,
                        'orders_filled': int(settle_result.get('filled_count') or 0),
                        'rejected_orders': int(settle_result.get('rejected_count') or 0),
                    }
                ],
            }
            daily_results.append(
                {
                    'signal_date': str(replay_dates[-1]),
                    'orders_created': created_count,
                    'orders_filled': int(settle_result.get('filled_count') or 0),
                    'rejected_orders': int(settle_result.get('rejected_count') or 0),
                    'metrics_recorded': 1 if metric else 0,
                    'window_force_close': True,
                    'reason': close_result.get('reason'),
                }
            )

    acceptance = None
    if run_acceptance and hasattr(db, 'run_execution_audit_acceptance'):
        acceptance = await db.run_execution_audit_acceptance(
            strategy_id=strategy_id,
            backfill=True,
        )

    return {
        'strategy_id': strategy_id,
        'replayed_days': replayed_days,
        'non_empty_days': non_empty_days,
        'orders_created': orders_created,
        'orders_filled': orders_filled,
        'rejected_orders': rejected_orders,
        'metrics_recorded': metrics_recorded,
        'start_date': str(replay_dates[0]) if replay_dates else None,
        'end_date': str(replay_dates[-1]) if replay_dates else None,
        'daily_results': daily_results,
        'last_day_result': last_day_result,
        'acceptance': acceptance,
    }


async def replay_strategies_history(
    service,
    db,
    strategies: list[dict],
    *,
    start_date: Optional[date],
    end_date: Optional[date],
    include_market_days: bool,
    max_dates: int,
    force_close_open_positions: bool,
    run_acceptance: bool,
    logger,
) -> dict:
    items = []
    replayed_days = 0
    non_empty_days = 0
    orders_created = 0
    orders_filled = 0
    rejected_orders = 0
    metrics_recorded = 0
    acceptance_status_counts: dict[str, int] = {}
    execution_audit_gate_status_counts: dict[str, int] = {}
    execution_hard_gate_passed_count = 0
    acceptance_overall_ready_count = 0
    acceptance_sample_gap_count = 0
    acceptance_realized_trade_count_total = 0

    def _count(target: dict[str, int], value: object, *, default: str = "missing") -> None:
        key = str(value or "").strip() or default
        target[key] = target.get(key, 0) + 1

    def _acceptance_has_sample_gap(payload: dict) -> bool:
        if "sample_gap" in {str(item or "").strip() for item in list(payload.get("gap_categories") or [])}:
            return True
        for detail in list(payload.get("blocker_details") or []):
            if isinstance(detail, dict) and str(detail.get("category") or "").strip() == "sample_gap":
                return True
        return False

    for strategy in list(strategies or []):
        try:
            result = await service.replay_strategy_history(
                db,
                strategy,
                start_date=start_date,
                end_date=end_date,
                include_market_days=include_market_days,
                max_dates=max_dates,
                force_close_open_positions=force_close_open_positions,
                run_acceptance=run_acceptance,
            )
        except Exception as exc:
            logger.warning(
                'StrategyIncubationService.replay_strategies_history failed for %s: %s',
                strategy.get('id'),
                exc,
            )
            result = {
                'strategy_id': strategy.get('id'),
                'error': str(exc),
                'replayed_days': 0,
                'non_empty_days': 0,
                'orders_created': 0,
                'orders_filled': 0,
                'rejected_orders': 0,
                'metrics_recorded': 0,
            }
        items.append(result)
        replayed_days += int(result.get('replayed_days') or 0)
        non_empty_days += int(result.get('non_empty_days') or 0)
        orders_created += int(result.get('orders_created') or 0)
        orders_filled += int(result.get('orders_filled') or 0)
        rejected_orders += int(result.get('rejected_orders') or 0)
        metrics_recorded += int(result.get('metrics_recorded') or 0)
        acceptance = result.get('acceptance')
        if isinstance(acceptance, dict):
            _count(acceptance_status_counts, acceptance.get('status'))
            trade_audit_summary = dict(acceptance.get('trade_audit_summary') or {})
            gate_status = (
                str(acceptance.get('execution_audit_gate_status') or '').strip()
                or str(trade_audit_summary.get('execution_audit_gate_status') or '').strip()
                or 'missing'
            )
            _count(execution_audit_gate_status_counts, gate_status)
            acceptance_matrix = dict(acceptance.get('acceptance_matrix') or {})
            if bool(acceptance_matrix.get('overall_ready')) or str(acceptance.get('status') or '') == 'ready':
                acceptance_overall_ready_count += 1
            if bool(acceptance.get('execution_hard_gate_passed')):
                execution_hard_gate_passed_count += 1
            if _acceptance_has_sample_gap(acceptance):
                acceptance_sample_gap_count += 1
            acceptance_realized_trade_count_total += int(trade_audit_summary.get('realized_trade_count') or 0)
    return {
        'count': len(list(strategies or [])),
        'replayed_days': replayed_days,
        'non_empty_days': non_empty_days,
        'orders_created': orders_created,
        'orders_filled': orders_filled,
        'rejected_orders': rejected_orders,
        'metrics_recorded': metrics_recorded,
        'acceptance_status_counts': acceptance_status_counts,
        'execution_audit_gate_status_counts': execution_audit_gate_status_counts,
        'execution_hard_gate_passed_count': execution_hard_gate_passed_count,
        'acceptance_overall_ready_count': acceptance_overall_ready_count,
        'acceptance_sample_gap_count': acceptance_sample_gap_count,
        'acceptance_realized_trade_count_total': acceptance_realized_trade_count_total,
        'items': items,
    }
