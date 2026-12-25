"""Backtest compatibility imports and strategy-to-result adapters."""

from __future__ import annotations

import logging
from typing import List, Dict, Any, Optional, Union as Union, Tuple

import numpy as np

# Keep previous import paths available to engine adapters and downstream callers.
from aiask_quant_core.slippage import SlippageCalculator as SlippageCalculator
from .benchmark import _extract_benchmark_returns as _extract_benchmark_returns
from .costs import (
    _ARRIVAL_PRICE_POLICY_BPS as _ARRIVAL_PRICE_POLICY_BPS,
    _CAPACITY_BUCKET_BPS as _CAPACITY_BUCKET_BPS,
    _POSITION_ASSUMPTION_PCT as _POSITION_ASSUMPTION_PCT,
    _attach_execution_audit,
    _estimate_capacity_penalty_bps as _estimate_capacity_penalty_bps,
    _estimate_implementation_shortfall as _estimate_implementation_shortfall,
    _resolve_position_pct as _resolve_position_pct,
)
from .execution import (
    _resolve_execution_price as _resolve_execution_price,
    _resolve_order_fill as _resolve_order_fill,
    _rolling_average_volume as _rolling_average_volume,
    _round_down_lot as _round_down_lot,
)
from .simulation import _simulate_trades_from_masks as _simulate_trades_from_masks
from .metrics import (
    _SLIPPAGE_NOTE as _SLIPPAGE_NOTE,
    _attach_equity_curve,
    _attach_advanced_metrics,
    _compute_profit_factor,
    _compute_expectancy,
)
from .validation import (
    _A_SHARE_MARKET_RULESETS as _A_SHARE_MARKET_RULESETS,
    _safe_float as _safe_float,
    _resolve_market_ruleset as _resolve_market_ruleset,
    _is_a_share_ruleset as _is_a_share_ruleset,
    _get_limit_ratio as _get_limit_ratio,
    _build_tradability_mask as _build_tradability_mask,
)
from .utils import (
    _ensure_dict_list as _ensure_dict_list,
    _compute_slippage_rate as _compute_slippage_rate,
    _resolve_slippage_model as _resolve_slippage_model,
    normalize_trade_date as normalize_trade_date,
)
from .strategy_base import StrategySignalEvent as StrategySignalEvent
from .strategies import (
    _backtest_ma_cross_jit as _backtest_ma_cross_jit,
    _backtest_ma_cross_with_trades_jit as _backtest_ma_cross_with_trades_jit,
    _backtest_momentum_jit as _backtest_momentum_jit,
    _backtest_rsi_jit as _backtest_rsi_jit,
)

logger = logging.getLogger(__name__)


def _finalize_backtest_payload(
    payload: Dict[str, Any],
    equity: np.ndarray,
    params: Optional[Dict[str, Any]] = None,
    *,
    closes: Optional[np.ndarray] = None,
    volumes: Optional[np.ndarray] = None,
) -> None:
    _attach_equity_curve(payload, equity)
    if bool(dict(params or {}).get("include_daily_equity")):
        payload["daily_equity"] = [float(value) for value in np.asarray(equity, dtype=np.float64)]
        payload["daily_equity_start_index"] = 0
    _attach_advanced_metrics(payload, equity, params=params)
    _attach_execution_audit(payload, params=params, closes=closes, volumes=volumes)
    # Compute profit_factor and expectancy from round trips
    profit_factor = _compute_profit_factor(payload)
    expectancy = _compute_expectancy(payload)
    payload["profit_factor"] = None if profit_factor is None else round(float(profit_factor), 4)
    payload["expectancy"] = round(expectancy, 4)
    # Compute avg_win / avg_loss
    round_trips = list(payload.get("round_trip_positions") or [])
    if round_trips:
        wins = [float(rt.get("realized_pnl") or 0.0) for rt in round_trips if float(rt.get("realized_pnl") or 0.0) > 0]
        losses = [
            abs(float(rt.get("realized_pnl") or 0.0)) for rt in round_trips if float(rt.get("realized_pnl") or 0.0) < 0
        ]
        payload["avg_win"] = round(sum(wins) / len(wins), 4) if wins else 0.0
        payload["avg_loss"] = round(sum(losses) / len(losses), 4) if losses else 0.0
        payload["payoff_ratio"] = (
            round((sum(wins) / len(wins)) / (sum(losses) / len(losses)), 4)
            if wins and losses and sum(losses) > 0
            else 0.0
        )


def _build_strategy_masks(
    strategy: str,
    closes: np.ndarray,
    params: Dict[str, Any],
    volumes: Optional[np.ndarray] = None,
    klines: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """为策略构建 entry/exit 掩码。"""
    n = len(closes)
    strategy = str(strategy or "").strip().lower()

    from .strategy_registry import StrategyRegistry

    runtime_instance, execution_semantic_mode = StrategyRegistry.create_runtime_strategy(strategy, params)
    if runtime_instance is not None:
        if klines and hasattr(runtime_instance, "generate_entry_exit_masks_from_klines"):
            try:
                return runtime_instance.generate_entry_exit_masks_from_klines(klines)
            except Exception as _swallowed:
                logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                pass
        if execution_semantic_mode == "compiled_dsl" or hasattr(runtime_instance, "generate_entry_exit_masks"):
            try:
                return runtime_instance.generate_entry_exit_masks(closes, volumes)
            except Exception as _swallowed:
                logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                pass

    if strategy == "ma_cross":
        short_period = max(2, int(params.get("short_period", 5)))
        long_period = max(short_period + 1, int(params.get("long_period", 20)))
        if n < long_period + 2:
            return None

        short_ma = np.full(n, np.nan, dtype=np.float64)
        long_ma = np.full(n, np.nan, dtype=np.float64)
        for i in range(short_period - 1, n):
            short_ma[i] = float(np.mean(closes[i - short_period + 1 : i + 1]))
        for i in range(long_period - 1, n):
            long_ma[i] = float(np.mean(closes[i - long_period + 1 : i + 1]))

        entry = np.zeros(n, dtype=bool)
        exit_ = np.zeros(n, dtype=bool)
        for i in range(long_period, n):
            if short_ma[i - 1] <= long_ma[i - 1] and short_ma[i] > long_ma[i]:
                entry[i] = True
            elif short_ma[i - 1] >= long_ma[i - 1] and short_ma[i] < long_ma[i]:
                exit_[i] = True
        return entry, exit_

    if strategy == "momentum":
        lookback = max(2, int(params.get("lookback", params.get("period", 20))))
        threshold = float(params.get("threshold", 0.02) or 0.02)
        if n < lookback + 2:
            return None

        momentum = np.zeros(n, dtype=np.float64)
        for i in range(lookback, n):
            base = closes[i - lookback]
            if base > 0:
                momentum[i] = (closes[i] - base) / base

        entry = momentum > threshold
        exit_ = momentum < -threshold
        entry[:lookback] = False
        exit_[:lookback] = False
        return entry, exit_

    if strategy == "rsi":
        rsi_period = max(2, int(params.get("rsi_period", 14)))
        oversold = float(params.get("oversold", 30) or 30)
        overbought = float(params.get("overbought", 70) or 70)
        if n < rsi_period + 2:
            return None

        rsi = np.full(n, np.nan, dtype=np.float64)
        for i in range(rsi_period, n):
            gains = 0.0
            losses = 0.0
            for j in range(i - rsi_period + 1, i + 1):
                change = closes[j] - closes[j - 1]
                if change > 0:
                    gains += change
                else:
                    losses -= change
            avg_gain = gains / rsi_period
            avg_loss = losses / rsi_period
            if avg_loss == 0:
                rsi[i] = 100.0
            else:
                rs = avg_gain / avg_loss
                rsi[i] = 100.0 - (100.0 / (1.0 + rs))

        entry = rsi < oversold
        exit_ = rsi > overbought
        entry[:rsi_period] = False
        exit_[:rsi_period] = False
        return entry, exit_

    # Fallback: try StrategyRegistry for user-submitted strategies
    klass = StrategyRegistry.get(strategy)
    if klass is not None:
        instance = klass()
        instance.set_parameters(params)
        return instance.generate_entry_exit_masks(closes, volumes)

    return None
