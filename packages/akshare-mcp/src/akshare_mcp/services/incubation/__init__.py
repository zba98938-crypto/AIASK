"""模拟盘孵化的服务入口和宿主装配。工作状态由单次订单批次持有。"""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, timezone
from functools import partial
from typing import Optional
from uuid import uuid4

from strategy_factory.api.semantic_contract import build_signal_evidence_records
from aiask_quant_core.storage.trade_audit_writer import record_trade_fill_from_order_and_trade

from . import metrics as _metrics
from . import replay as _replay
from . import settlement as _settlement
from . import signals as _signals
from .accounts import PaperAccountStore
from .closing import close_positions
from .evidence import (
    _infer_symbol_regime_from_db as _infer_symbol_regime_from_db,
    _per_symbol_regime_enabled as _per_symbol_regime_enabled,
    _resolve_signal_regime as _resolve_signal_regime,
    persist_runtime_signal_evidence,
    persist_signal_evidence,
)
from .orders import OrderHooks, SignalOrderBatch
from .policy import snapshot_playbook
from .signals import (
    _as_dict, _dedup_strings, _infer_symbol_regime as _infer_symbol_regime,
    _runtime_execution_guard, _runtime_playbook_for_strategy,
)
from .support import (
    DEFAULT_INCUBATION_CAPITAL, DEFAULT_INCUBATION_RULES, _build_position_id,
    _build_signal_id as _build_signal_id, _find_open_trade_position as _find_open_trade_position,
    _get_async_db_method, _get_db_acquire, _parse_datetime as _parse_datetime, _safe_float, _safe_int,
    _safe_rules_dict, _save_trade_position_seed as _save_trade_position_seed,
)

logger = logging.getLogger(__name__)


# Paper execution: a signal confirmed at the close of session S executes at the
# open of the first bar after S (the backtest's next_open policy). On 2026-10-20
# settlement used "the close on or before S, else the order's own price", so 241
# 000002 positions opened at 10-16's close of 3.66.
PENDING_MARKET_DATA = 'pending_market_data'
EXECUTION_WINDOW_MISSED = 'execution_window_missed'
_SESSION_OPEN_UTC = datetime.min.time().replace(hour=1, minute=30)  # 09:30 Asia/Shanghai


def _max_execution_lag_sessions() -> int:
    """Sessions an order may trail the settlement session before it expires.

    The default of 1 tolerates one missed evening run. Longer gaps mean the
    system was not trading; filling then would invent an execution.
    """
    return max(0, _safe_int(os.getenv('INCUBATION_MAX_EXECUTION_LAG_SESSIONS'), 1))


def _bar_day(bar: dict) -> Optional[date]:
    raw = (bar or {}).get('date') or (bar or {}).get('trade_date') or (bar or {}).get('time')
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw or '')[:10])
    except ValueError:
        return None


def _tradable_bar(bar: dict) -> bool:
    """A bar someone could have traded on: a positive open, and volume when the row carries it.

    Suspended days can appear as zero-volume rows that repeat the last close.
    """
    if _safe_float((bar or {}).get('open'), 0.0) <= 0:
        return False
    volume = (bar or {}).get('volume')
    return volume is None or _safe_float(volume, 0.0) > 0


def _as_day(value) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or '')[:10])
    except ValueError:
        return None


def _strategy_account_risk_rules(strategy: dict) -> dict:
    return _signals.strategy_account_risk_rules(
        strategy,
        playbook_for_strategy=_runtime_playbook_for_strategy,
        safe_float=_safe_float,
        safe_rules_dict=_safe_rules_dict,
        default_rules=DEFAULT_INCUBATION_RULES,
    )


def _resolve_strategy_target_codes(strategy: dict) -> set[str]:
    return _signals.resolve_strategy_target_codes(strategy, logger=logger)


def _runtime_action_lineage(strategy: dict, reason: str) -> dict:
    return _signals.runtime_action_lineage(
        strategy,
        reason,
        playbook_for_strategy=_runtime_playbook_for_strategy,
        as_dict=_as_dict,
        dedup_strings=_dedup_strings,
    )


async def _record_trade_audit_fill(db, order: dict, trade: dict) -> Optional[dict]:
    return await record_trade_fill_from_order_and_trade(
        db,
        order,
        trade,
        source="incubation_settlement",
    )


def _order_hooks() -> OrderHooks:
    return OrderHooks(
        position_id=_build_position_id,
        persist_signal=partial(persist_signal_evidence, build_records=build_signal_evidence_records),
        persist_runtime=partial(persist_runtime_signal_evidence, lineage_for=_runtime_action_lineage),
    )


class StrategyIncubationService(PaperAccountStore):
    async def ensure_account(self, db, strategy: dict, stage: str = 'warmup', source_run_id: Optional[str] = None) -> dict:
        return await self._bind_account(db, strategy, stage, source_run_id, risk_rules=_strategy_account_risk_rules)

    async def _latest_price(self, db, code: str) -> Optional[float]:
        try:
            klines = await db.get_klines(code, limit=1)
            if klines:
                return float(klines[-1].get('close') or 0) or None
        except Exception as _swallowed:
            logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None
        return None

    async def _price_on_or_before(self, db, code: str, as_of_date: Optional[date] = None) -> Optional[float]:
        code_token = str(code or '').strip()
        if not code_token:
            return None
        if as_of_date is None:
            return await self._latest_price(db, code_token)
        if hasattr(db, 'get_klines'):
            try:
                klines = await db.get_klines(
                    code_token,
                    end_date=str(as_of_date),
                    limit=1,
                )
                if klines:
                    return float((klines[-1] or {}).get('close') or 0.0) or None
            except Exception as _swallowed:
                logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
        # No fallback to the newest bar: it may lie after as_of_date, and a
        # decision dated as_of_date must not see it.
        return None

    async def _bars_between(self, db, code: str, first_day: date, last_day: date) -> Optional[list[dict]]:
        """Daily bars with first_day <= day <= last_day, ascending, one per day. None if unreadable."""
        return await _settlement.bars_between(
            db,
            code,
            first_day,
            last_day,
            logger=logger,
            bar_day=_bar_day,
        )

    async def _execution_bar(self, db, code: str, signal_date: date, settle_date: date) -> dict:
        """The first tradable bar E with signal_date < E <= settle_date, and how far E trails settle_date.

        Returns ``status``: ``ok`` (with ``bar``, ``day``, ``lag_sessions``),
        ``no_bar`` or ``unreadable``. Sessions are counted on this code's own
        bars, so days it was suspended do not count as missed.
        """
        return await _settlement.execution_bar(
            self,
            db,
            code,
            signal_date,
            settle_date,
            bar_day=_bar_day,
            tradable_bar=_tradable_bar,
        )

    @staticmethod
    def _sessions_after_execution(
        execution_day: date,
        settle_date: date,
        tradable_bars: list[dict],
    ) -> int:
        """Count this security's tradable bars strictly after E through T.

        Its own bars distinguish a suspended security from an exchange session
        missed by a stopped runner, without depending on strategy-factory's
        private trading-calendar implementation.
        """
        return _settlement.sessions_after_execution(
            execution_day,
            settle_date,
            tradable_bars,
            bar_day=_bar_day,
        )

    async def _mark_on_or_before(self, db, code: str, settle_date: date) -> Optional[tuple[float, date]]:
        """Newest close at or before settle_date, with its day. Never a bar after settle_date."""
        return await _settlement.mark_on_or_before(
            db,
            code,
            settle_date,
            safe_float=_safe_float,
            logger=logger,
            bar_day=_bar_day,
        )

    @staticmethod
    def _session_open_timestamp(trade_date: date) -> datetime:
        """09:30 Asia/Shanghai on trade_date, as the +00:00 timestamp paper_trades already use."""
        return datetime.combine(trade_date, _SESSION_OPEN_UTC, tzinfo=timezone.utc)

    @staticmethod
    def _execution_timestamp(signal_date) -> datetime:
        resolved_date = _as_day(signal_date)
        if resolved_date is None:
            # It used to fall back to date.today(), stamping evidence with the wall clock.
            raise ValueError(f"execution timestamp needs a trading date, got {signal_date!r}")
        return datetime.combine(resolved_date, datetime.min.time(), tzinfo=timezone.utc)

    async def _list_positions(self, db, account_id: str) -> list[dict]:
        return await _settlement.list_positions(db, account_id, get_async_db_method=_get_async_db_method)

    async def _save_position(self, db, position: dict) -> dict:
        return await _settlement.save_position(db, position, get_async_db_method=_get_async_db_method)

    async def _save_trade(self, db, trade: dict) -> dict:
        return await _settlement.save_trade(db, trade, get_async_db_method=_get_async_db_method)

    async def _update_order(self, db, order_id: int, updates: dict) -> Optional[dict]:
        return await _settlement.update_order(db, order_id, updates, get_async_db_method=_get_async_db_method)

    async def _save_nav_snapshot(self, db, account: dict, nav_date: date, cash: float, market_value: float) -> dict:
        return await _settlement.save_nav_snapshot(
            self,
            db,
            account,
            nav_date,
            cash,
            market_value,
            get_async_db_method=_get_async_db_method,
            default_capital=DEFAULT_INCUBATION_CAPITAL,
        )

    async def _list_settleable_orders(
        self,
        db,
        *,
        strategy_id: str,
        account_id: str,
        signal_date: date,
    ) -> list[dict]:
        return await _settlement.list_settleable_orders(
            db,
            strategy_id=strategy_id,
            account_id=account_id,
            signal_date=signal_date,
            logger=logger,
            get_async_db_method=_get_async_db_method,
            get_db_acquire=_get_db_acquire,
        )

    async def _carried_pending_keys(self, db, *, strategy_id: str, account_id: str, signal_date: date) -> set[tuple]:
        """(code, direction) of orders from earlier sessions that have not executed yet.

        Orders now wait at least one session for their execution bar. Without
        this, every run would add another order for a code whose earlier
        order is still waiting.
        """
        return await _settlement.carried_pending_keys(
            self,
            db,
            strategy_id=strategy_id,
            account_id=account_id,
            signal_date=signal_date,
            as_day=_as_day,
        )

    async def settle_orders(self, db, strategy: dict, signal_date: Optional[date] = None) -> dict:
        """Settle pending orders against settlement session T (``signal_date``).

        An order decided at the close of S fills at the open of the first
        tradable bar E with S < E <= T; positions are marked at the newest
        close on or before T. Without such a bar the order stays pending
        (``pending_market_data``). When E trails T by more than
        ``INCUBATION_MAX_EXECUTION_LAG_SESSIONS`` sessions the order expires
        (``execution_window_missed``): the system was not trading then.
        Neither the order's own price nor a bar outside S..T is ever used.
        """
        return await _settlement.settle_orders(
            self,
            db,
            strategy,
            signal_date,
            safe_float=_safe_float,
            default_capital=DEFAULT_INCUBATION_CAPITAL,
            as_day=_as_day,
            pending_market_data=PENDING_MARKET_DATA,
            execution_window_missed=EXECUTION_WINDOW_MISSED,
            max_execution_lag_sessions=_max_execution_lag_sessions,
            record_trade_audit_fill=_record_trade_audit_fill,
            new_uuid=uuid4,
        )

    async def sync_signals_to_orders(self, db, strategy: dict, signal_date: date) -> dict:
        ensure = await self.ensure_account(db, strategy)
        account = ensure['account']
        batch = SignalOrderBatch(self, db, strategy, signal_date, account, _order_hooks())
        return await batch.run(
            snapshot_playbook(_runtime_playbook_for_strategy(strategy)),
            _runtime_execution_guard(strategy),
            _resolve_strategy_target_codes,
        )

    async def force_close_open_positions(
        self,
        db,
        strategy: dict,
        signal_date: date,
        *,
        reason: str = 'replay_window_end_forced_exit',
        source: str = 'history_replay',
        codes=None,
        position_ids=None,
    ) -> dict:
        ensure = await self.ensure_account(db, strategy)
        account = ensure['account']
        account_id = account['id']
        runtime_playbook = _runtime_playbook_for_strategy(strategy)
        return await close_positions(
            self, db, strategy, signal_date, account_id, runtime_playbook, _order_hooks(),
            reason=reason, source=source, codes=codes, position_ids=position_ids,
        )

    # Fix #12: 6 阶段孵化映射
    @staticmethod
    def _derive_incubation_stage(overview: dict, open_risk_count: int = 0) -> str:
        """根据信号质量与风险状态推导当前阶段。"""
        return _metrics.derive_incubation_stage(overview, open_risk_count)

    async def record_metrics(self, db, strategy: dict, metric_date: Optional[date] = None) -> Optional[dict]:
        return await _metrics.record_metrics(
            self,
            db,
            strategy,
            metric_date,
            get_async_db_method=_get_async_db_method,
            default_capital=DEFAULT_INCUBATION_CAPITAL,
            as_day=_as_day,
        )

    async def process_strategies(self, db, strategies: list[dict], signal_date: Optional[date] = None) -> dict:
        session_source = 'caller'
        if signal_date is None:
            # Was date.today(): a weekend run dated orders, fills and NAV with
            # a session absent from kline_1d.
            from aiask_quant_core.market_session import resolve_session_date

            session = await resolve_session_date(db)
            signal_date, session_source = session['date'], session['source']
        accounts_bound = 0
        orders_created = 0
        orders_filled = 0
        rejected_orders = 0
        nav_snapshots = 0
        metrics_recorded = 0
        skip_reason_counts: dict[str, int] = {}
        items = []
        for strategy in strategies:
            try:
                # Normalize JSON-text params/factor_weights from SQLite rows.
                if not isinstance(strategy, dict):
                    continue
                strategy = dict(strategy)
                for key in ("params", "factor_weights"):
                    value = strategy.get(key)
                    if isinstance(value, str):
                        text = value.strip()
                        if not text:
                            strategy[key] = {}
                        else:
                            try:
                                import json as _json
                                strategy[key] = _json.loads(text)
                            except Exception:
                                strategy[key] = {}
                    elif value is None:
                        strategy[key] = {}
                ensure = await self.ensure_account(db, strategy)
                accounts_bound += 1 if ensure.get('created') else 0
                sync_result = await self.sync_signals_to_orders(db, strategy, signal_date)
                settle_result = await self.settle_orders(db, strategy, signal_date)
                metric = await self.record_metrics(db, strategy, signal_date)
                orders_created += int(sync_result.get('created_count') or 0)
                orders_filled += int(settle_result.get('filled_count') or 0)
                rejected_orders += int(settle_result.get('rejected_count') or 0)
                nav_snapshots += 1 if settle_result.get('nav_snapshot') else 0
                metrics_recorded += 1 if metric else 0
                for reason, count in dict(sync_result.get('skip_reason_counts') or {}).items():
                    token = str(reason or 'unknown').strip() or 'unknown'
                    skip_reason_counts[token] = int(skip_reason_counts.get(token) or 0) + int(count or 0)
                items.append({
                    'strategy_id': strategy.get('id'),
                    'account_id': (ensure.get('account') or {}).get('id'),
                    'orders_created': sync_result.get('created_count', 0),
                    'orders_skipped': sync_result.get('skipped_count', 0),
                    'skip_reason_counts': dict(sync_result.get('skip_reason_counts') or {}),
                    'orders_filled': settle_result.get('filled_count', 0),
                    'rejected_orders': settle_result.get('rejected_count', 0),
                    'expired_orders': settle_result.get('expired_count', 0),
                    'deferred_counts': dict(settle_result.get('deferred_counts') or {}),
                    'nav': (settle_result.get('nav_snapshot') or {}).get('total_value'),
                    'decision': (metric or {}).get('decision'),
                })
            except Exception as exc:
                logger.warning('StrategyIncubationService.process_strategies failed for %s: %s', strategy.get('id'), exc)
                items.append({'strategy_id': strategy.get('id'), 'error': str(exc)})
        return {
            'count': len(strategies),
            'signal_date': str(signal_date),
            'session_source': session_source,
            'accounts_bound': accounts_bound,
            'orders_created': orders_created,
            'orders_filled': orders_filled,
            'rejected_orders': rejected_orders,
            'skip_reason_counts': dict(skip_reason_counts),
            'nav_snapshots': nav_snapshots,
            'metrics_recorded': metrics_recorded,
            'items': items,
        }

    async def _resolve_replay_dates(
        self,
        db,
        strategy: dict,
        *,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        include_market_days: bool = True,
        max_dates: int = 1500,
    ) -> list[date]:
        return await _replay.resolve_replay_dates(
            db,
            strategy,
            start_date=start_date,
            end_date=end_date,
            include_market_days=include_market_days,
            max_dates=max_dates,
            logger=logger,
            resolve_strategy_target_codes=_resolve_strategy_target_codes,
            date_type=date,
        )

    async def replay_strategy_history(
        self,
        db,
        strategy: dict,
        *,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        include_market_days: bool = True,
        max_dates: int = 1500,
        force_close_open_positions: bool = False,
        run_acceptance: bool = True,
    ) -> dict:
        return await _replay.replay_strategy_history(
            self,
            db,
            strategy,
            start_date=start_date,
            end_date=end_date,
            include_market_days=include_market_days,
            max_dates=max_dates,
            force_close_open_positions=force_close_open_positions,
            run_acceptance=run_acceptance,
        )

    async def replay_strategies_history(
        self,
        db,
        strategies: list[dict],
        *,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        include_market_days: bool = True,
        max_dates: int = 1500,
        force_close_open_positions: bool = False,
        run_acceptance: bool = True,
    ) -> dict:
        return await _replay.replay_strategies_history(
            self,
            db,
            strategies,
            start_date=start_date,
            end_date=end_date,
            include_market_days=include_market_days,
            max_dates=max_dates,
            force_close_open_positions=force_close_open_positions,
            run_acceptance=run_acceptance,
            logger=logger,
        )


_incubation_service: Optional[StrategyIncubationService] = None


def get_strategy_incubation_service() -> StrategyIncubationService:
    global _incubation_service
    if _incubation_service is None:
        _incubation_service = StrategyIncubationService()
    return _incubation_service
