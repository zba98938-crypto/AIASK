"""孵化指标：账户执行统计、净值与风险评估、阶段及指标记录。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional


def derive_incubation_stage(overview: dict, open_risk_count: int) -> str:
    from ..strategy_lifecycle_shared import resolve_incubation_pipeline_stage

    if str(overview.get('pipeline_stage') or '').strip():
        return str(overview.get('pipeline_stage'))
    return resolve_incubation_pipeline_stage(
        overview.get('signal_quality') or {},
        open_risk_count=open_risk_count,
        execution_audit_gate_status=overview.get('execution_audit_gate_status'),
    )


@dataclass(frozen=True)
class NavMeasurement:
    as_of_date: date | None
    is_current: bool
    total_value: float | None
    cash: float | None
    market_value: float | None
    daily_return: float | None
    max_drawdown: float | None
    sharpe_ratio: float | None


def measure_nav(nav_rows: list[dict], metric_day: date, *, as_day) -> NavMeasurement:
    """Rows are chronological newest first, bounded by the caller's measurement day."""
    latest_nav = nav_rows[0] if nav_rows else None
    nav_as_of_date = as_day((latest_nav or {}).get('nav_date'))
    nav_is_current = latest_nav is not None and nav_as_of_date == metric_day
    if nav_is_current:
        total_value = float(latest_nav.get('total_value')) if latest_nav.get('total_value') is not None else None
        cash = float(latest_nav.get('cash')) if latest_nav.get('cash') is not None else None
        market_value = float(latest_nav.get('market_value')) if latest_nav.get('market_value') is not None else None
        daily_return = float(latest_nav.get('daily_return')) if latest_nav.get('daily_return') is not None else None
    else:
        # Historical NAV is not a measurement for metric_date. Preserve
        # the signal/execution metrics, but do not relabel an older balance
        # as current financial evidence.
        total_value = cash = market_value = daily_return = None

    nav_values = [float(row.get('total_value') or 0) for row in reversed(nav_rows)]
    max_drawdown = None
    if nav_is_current and nav_values:
        peak = nav_values[0]
        max_drawdown = 0.0
        for value in nav_values:
            peak = max(peak, value)
            if peak > 0:
                max_drawdown = max(max_drawdown, (peak - value) / peak)

    returns = [float(row.get('daily_return') or 0) for row in nav_rows if row.get('daily_return') is not None]
    # Fix #9: 至少需要 20 个数据点才能计算有统计意义的 Sharpe
    if nav_is_current and len(returns) >= 20:
        mean_r = sum(returns) / len(returns)
        variance = sum((item - mean_r) ** 2 for item in returns) / max(len(returns) - 1, 1)
        std_r = variance ** 0.5
        sharpe_ratio = (mean_r / std_r) * (252 ** 0.5) if std_r > 0 else None
    else:
        sharpe_ratio = None
    return NavMeasurement(
        nav_as_of_date, nav_is_current, total_value, cash, market_value, daily_return, max_drawdown, sharpe_ratio,
    )


async def _execution_totals(db, account_ids, *, into=None):
    async with db.acquire() as conn:
        placeholders = ", ".join(f"${i + 1}" for i in range(len(account_ids)))
        summary = await conn.fetchrow(
            f"""
                SELECT
                    COALESCE(SUM(CASE WHEN status IN ('pending','submitted') THEN 1 ELSE 0 END), 0) AS total_orders,
                    COALESCE(SUM(CASE WHEN status = 'filled' THEN 1 ELSE 0 END), 0) AS filled_orders
                FROM paper_orders
                WHERE account_id IN ({placeholders})
                """,
            *account_ids,
        )
        trade_summary = await conn.fetchrow(
            f"""
                SELECT COUNT(*) AS total_trades, COALESCE(SUM(amount), 0) AS trade_amount
                FROM paper_trades
                WHERE account_id IN ({placeholders})
                """,
            *account_ids,
        )
    # Fold in order. If a later value is malformed the caller retains
    # counters already read and records the partial aggregation error.
    totals = {} if into is None else into
    for key, row, number in (
        ("total_orders", summary, int),
        ("filled_orders", summary, int),
        ("total_trades", trade_summary, int),
        ("trade_amount", trade_summary, float),
    ):
        prior = number(totals.get(key) or 0) if into is not None else None
        value = number((row or {}).get(key) or 0)
        totals[key] = value if prior is None else prior + value
    return totals


async def _execution_summary(db, strategy, account_id, order_summary):
    # Execution evidence is account-scoped, but a strategy's active
    # incubation accounts can span stages (ensure_account only upgrades
    # warmup->paper; legacy 2026-07 backfilled trades live on the warmup
    # account while metrics bind to the paper one). The 2026-10-19 cohort
    # shipped total_trades=0 for three lsmap strategies whose warmup
    # accounts held 10 trades each. Aggregate orders/trades across the
    # strategy's ACTIVE incubation accounts (nav keeps the bound account,
    # it is the account the engine marks to market), and sign the
    # aggregation in the metadata so readers can tell the two apart.
    execution_account_ids = [account_id]
    # Accounts whose counters actually reached order_summary; differs from
    # execution_account_ids only when a read failed, which is then named in
    # execution_aggregation_errors instead of being swallowed.
    aggregated_account_ids = [account_id]
    execution_aggregation_errors: list[str] = []
    if hasattr(db, 'acquire'):
        try:
            async with db.acquire() as conn:
                exclusions_present = bool(await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_evidence_exclusions')"
                ))
                exclusion_filter = (
                    "AND NOT EXISTS (SELECT 1 FROM paper_evidence_exclusions e "
                    "WHERE e.account_id = a.account_id)"
                    if exclusions_present else ""
                )
                rows = await conn.fetch(
                    f"""
                        SELECT a.account_id
                        FROM strategy_incubation_accounts a
                        WHERE a.strategy_id = $1 AND a.status = 'active'
                          {exclusion_filter}
                        ORDER BY a.bound_at
                        """,
                    strategy['id'],
                )
                for row in rows:
                    value = row['account_id'] if not isinstance(row, dict) else row.get('account_id')
                    if value and value not in execution_account_ids:
                        execution_account_ids.append(value)
        except Exception as exc:
            execution_aggregation_errors.append(f"list_accounts:{type(exc).__name__}:{exc}")

    if order_summary is None:
        aggregated_account_ids = list(execution_account_ids)
        order_summary = await _execution_totals(db, execution_account_ids)
    elif len(execution_account_ids) > 1:
        # Primary path already read the bound account only; fold the other
        # active accounts into the execution counters without disturbing
        # the nav source.
        extra = execution_account_ids[1:]
        try:
            if hasattr(db, 'acquire'):
                await _execution_totals(db, extra, into=order_summary)
                aggregated_account_ids.extend(extra)
        except Exception as exc:
            execution_aggregation_errors.append(f"fold_accounts:{type(exc).__name__}:{exc}")
    return order_summary, aggregated_account_ids, execution_account_ids, execution_aggregation_errors


@dataclass(frozen=True)
class _Performance:
    hit_rate_5d: float
    forward_ic_5d: float
    forward_sharpe_5d: float
    total_signals: int
    turnover_rate: float | None
    exposure_rate: float | None
    alpha_decay: float
    drift_score: float | None


async def _financial_metrics(db, strategy: dict, nav: NavMeasurement, order_summary: dict) -> _Performance:
    signal_stats = await db.get_signal_stats(strategy['id'])
    hit_rate_5d = float((signal_stats.get('hit_rate') or {}).get(5, (signal_stats.get('hit_rate') or {}).get('5', 0)) or 0)
    forward_ic_5d = float((signal_stats.get('forward_ic') or {}).get(5, (signal_stats.get('forward_ic') or {}).get('5', 0)) or 0)
    forward_sharpe_5d = float((signal_stats.get('forward_sharpe') or {}).get(5, (signal_stats.get('forward_sharpe') or {}).get('5', 0)) or 0)
    total_signals = int(signal_stats.get('total_signals') or 0)

    metrics = await db.get_strategy_metrics(strategy['id'])
    backtest = next((item for item in metrics if item.get('period') in ('all', 'backtest')), {})
    baseline_sharpe = float(backtest.get('sharpe_ratio') or 0)
    baseline_mdd = abs(float(backtest.get('max_drawdown') or 0))
    alpha_decay = max(0.0, baseline_sharpe - max(forward_sharpe_5d, 0.0))
    drift_score = (
        (abs(nav.max_drawdown - baseline_mdd) + abs(baseline_sharpe - forward_sharpe_5d)) / 2
        if nav.max_drawdown is not None and (baseline_sharpe or baseline_mdd)
        else None
    )
    exposure_rate = (
        nav.market_value / nav.total_value
        if nav.market_value is not None and nav.total_value is not None and nav.total_value > 0
        else None
    )
    turnover_rate = (
        float(order_summary.get('trade_amount') or 0.0) / nav.total_value
        if nav.total_value is not None and nav.total_value > 0
        else None
    )
    return _Performance(
        hit_rate_5d, forward_ic_5d, forward_sharpe_5d, total_signals,
        turnover_rate, exposure_rate, alpha_decay, drift_score,
    )


def _metric_fields(nav: NavMeasurement, performance: _Performance, account, order_summary, signal_quality_5d, default_capital):
    """Format only after overview and risk reads, in the persisted field order."""
    return {
        'total_value': round(nav.total_value, 4) if nav.total_value is not None else None,
        'cash': round(nav.cash, 4) if nav.cash is not None else None,
        'market_value': round(nav.market_value, 4) if nav.market_value is not None else None,
        'nav': round(nav.total_value / max(float(account.get('initial_capital') or default_capital), 1.0), 6) if nav.total_value is not None else None,
        'daily_return': round(nav.daily_return, 6) if nav.daily_return is not None else None,
        'max_drawdown': round(nav.max_drawdown, 6) if nav.max_drawdown is not None else None,
        'sharpe_ratio': round(nav.sharpe_ratio, 6) if nav.sharpe_ratio is not None else None,
        'hit_rate_5d': round(performance.hit_rate_5d, 6),
        'hit_rate_lcb_5d': round(float(signal_quality_5d.get('hit_rate_lcb') or 0.0), 6) if signal_quality_5d.get('hit_rate_lcb') is not None else None,
        'skill_lcb_5d': round(float(signal_quality_5d.get('skill_lcb') or 0.0), 6) if signal_quality_5d.get('skill_lcb') is not None else None,
        'effective_n_5d': int(signal_quality_5d.get('effective_n') or 0) if signal_quality_5d.get('effective_n') is not None else None,
        'recent_hit_rate_5d': round(float(signal_quality_5d.get('recent_hit_rate') or 0.0), 6) if signal_quality_5d.get('recent_hit_rate') is not None else None,
        'recent_skill_lcb_5d': round(float(signal_quality_5d.get('recent_skill_lcb') or 0.0), 6) if signal_quality_5d.get('recent_skill_lcb') is not None else None,
        'stability_gap_5d': round(float(signal_quality_5d.get('stability_gap') or 0.0), 6) if signal_quality_5d.get('stability_gap') is not None else None,
        'forward_ic_5d': round(performance.forward_ic_5d, 6),
        'forward_sharpe_5d': round(performance.forward_sharpe_5d, 6),
        'total_signals': performance.total_signals,
        'total_orders': int(order_summary.get('total_orders') or 0),
        'total_trades': int(order_summary.get('total_trades') or 0),
        'turnover_rate': round(performance.turnover_rate, 6) if performance.turnover_rate is not None else None,
        'exposure_rate': round(performance.exposure_rate, 6) if performance.exposure_rate is not None else None,
        'alpha_decay': round(performance.alpha_decay, 6),
        'drift_score': round(performance.drift_score, 6) if performance.drift_score is not None else None,
    }


async def _account_window(db, account_id, metric_date, get_async_db_method, as_day):
    nav_rows_method = get_async_db_method(db, 'get_paper_nav_rows')
    if nav_rows_method is not None:
        nav_rows = await nav_rows_method(account_id, limit=60)
        order_summary = await db.get_paper_order_summary(account_id)
    else:
        async with db.acquire() as conn:
            nav_rows = [dict(row) for row in await conn.fetch(
                "SELECT * FROM paper_nav WHERE account_id=$1 ORDER BY nav_date DESC LIMIT 60",
                account_id,
            )]
        order_summary = None

    metric_day = as_day(metric_date)
    nav_rows = [
        row for row in nav_rows
        if (nav_day := as_day(row.get('nav_date'))) is not None
        and (metric_day is None or nav_day <= metric_day)
    ]
    return nav_rows, metric_day, order_summary


async def _record_decision(service, db, strategy, account_id, metric_date, metric, overview, get_async_db_method):
    update_account_status_method = get_async_db_method(db, 'update_paper_account_status')
    if update_account_status_method is not None:
        await update_account_status_method(
            account_id,
            'active',
            stage=metric.get('stage') or 'warmup',
            promotion_candidate=bool(overview.get('promotion_ready')),
        )
    await service._record_domain_event(
        db,
        strategy['id'],
        'incubation.metric_recorded',
        {
            'account_id': account_id,
            'metric_date': str(metric_date),
            'decision': metric.get('decision'),
            'stage': metric.get('stage'),
            'nav': metric.get('nav'),
            'promotion_candidate': bool(overview.get('promotion_ready')),
        },
        correlation_id=str(metric_date),
    )
    return metric


async def record_metrics(
    service,
    db,
    strategy: dict,
    metric_date: Optional[date],
    *,
    get_async_db_method,
    default_capital: float,
    as_day,
) -> Optional[dict]:
    from aiask_quant_core.market_session import resolve_session_date

    market_session = await resolve_session_date(db)
    if metric_date is None:
        metric_date = market_session['date']
    elif metric_date != market_session['date']:
        market_session = {
            'date': metric_date,
            'source': 'caller',
            'latest_bar_date': market_session.get('latest_bar_date'),
            'coverage': market_session.get('coverage'),
        }
    binding = await service.ensure_account(db, strategy)
    account = binding['account']
    account_id = account['id']

    nav_rows, metric_day, bound_orders = await _account_window(
        db, account_id, metric_date, get_async_db_method, as_day
    )
    order_summary, aggregated_account_ids, execution_account_ids, execution_aggregation_errors = (
        await _execution_summary(db, strategy, account_id, bound_orders)
    )
    nav = measure_nav(nav_rows, metric_day, as_day=as_day)
    performance = await _financial_metrics(db, strategy, nav, order_summary)
    from ..strategy_lifecycle_shared import build_incubation_overview as _build_incubation_overview
    overview = await _build_incubation_overview(db, strategy)
    signal_quality = dict(overview.get('signal_quality') or {})
    execution_quality = dict(overview.get('execution_quality') or {})
    signal_quality_5d = dict((signal_quality.get('by_horizon') or {}).get('5') or {})
    overview_without_signal_quality = dict(overview)
    overview_without_signal_quality.pop('signal_quality', None)
    overview_without_signal_quality.pop('execution_quality', None)
    decision = 'promote' if overview.get('promotion_ready') else ('observe' if not overview.get('deprecation_risk') else 'halt')
    open_risk_count = 0
    if hasattr(db, 'list_strategy_runtime_risk_events'):
        open_risks = await db.list_strategy_runtime_risk_events(
            strategy_id=str(strategy['id']),
            status='open',
            limit=20,
        )
        open_risk_count = len(list(open_risks or []))
    derived_stage = service._derive_incubation_stage(overview, open_risk_count=open_risk_count)

    metric = await db.save_strategy_incubation_metric(strategy['id'], metric_date, {
        'account_id': account_id,
        # Fix #12: 使用完整的 6 阶段映射替代二元分类
        'stage': derived_stage,
        **_metric_fields(nav, performance, account, order_summary, signal_quality_5d, default_capital),
        'blockers': overview.get('blockers') or [],
        'risk_flags': overview.get('risk_flags') or [],
        'decision': decision,
        'metadata': {
            'market_session': {
                'date': str(metric_date),
                'source': market_session.get('source'),
                'latest_bar_date': str(market_session.get('latest_bar_date'))
                if market_session.get('latest_bar_date') else None,
                'coverage': market_session.get('coverage'),
            },
            'valuation': {
                'status': 'measured' if nav.is_current else 'unmeasurable',
                'reason_code': None if nav.is_current else 'nav_not_measured_for_metric_date',
                'as_of_date': nav.as_of_date.isoformat() if nav.as_of_date else None,
            },
            'overview': overview_without_signal_quality,
            'signal_quality': signal_quality,
            'execution_quality': execution_quality,
            'binding_created': bool(binding.get('created')),
            'open_risk_count': open_risk_count,
            'execution_accounts': aggregated_account_ids,
            'execution_accounts_active': execution_account_ids,
            'execution_aggregation_errors': execution_aggregation_errors,
        },
    })
    return await _record_decision(
        service, db, strategy, account_id, metric_date, metric, overview, get_async_db_method
    )
