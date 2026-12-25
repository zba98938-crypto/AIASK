"""Single-instrument strategy selection, JIT execution and daily replay adapters."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

import numpy as np

from ._engine_support import _build_strategy_masks, _finalize_backtest_payload
from .costs import slippage_calculator
from .simulation import _simulate_trades_from_masks
from .strategies import (
    _backtest_ma_cross_jit,
    _backtest_ma_cross_with_trades_jit,
    _backtest_momentum_jit,
    _backtest_rsi_jit,
)
from .strategy_registry import StrategyRegistry
from .utils import _compute_slippage_rate
from .validation import InvalidHistory, _build_tradability_mask, _safe_float, single_history


def _has_execution_overrides(params: dict[str, Any]) -> bool:
    return any(
        [
            params.get("max_position_pct") is not None,
            bool(str(params.get("position_assumption") or "").strip()),
            bool(str(params.get("target_weight_scheme") or "").strip()),
            bool(str(params.get("market_ruleset") or "").strip()),
            bool(params.get("t_plus_one")),
            int(params.get("min_trade_lot") or 0) > 1,
            _safe_float(params.get("market_impact_bps", 0.0), 0.0) > 0,
            _safe_float(params.get("sell_tax_rate", 0.0), 0.0) > 0,
            str(params.get("execution_price_policy") or "").strip().lower() == "next_open",
            int(params.get("trade_start_index") or 0) > 0,
        ]
    )


def _rsi_arguments(params: dict[str, Any]) -> tuple[Any, ...]:
    # Parse in the same order for both execution modes. Invalid values must
    # still fail even when the strategy ultimately uses the daily replay.
    rsi_period = params.get("rsi_period", 12)
    oversold = params.get("oversold", 18)
    overbought = params.get("overbought", 64)
    regime_filter_enabled = 1 if bool(params.get("regime_filter_enabled", True)) else 0
    noise_filter_enabled = 1 if bool(params.get("noise_filter_enabled", True)) else 0
    noise_window = int(params.get("noise_window", 6) or 6)
    noise_ceiling = float(params.get("noise_ceiling", 6.0) or 6.0)
    bearish_regime_threshold = float(params.get("bearish_regime_threshold", -0.05) or -0.05)
    regime_break_threshold = float(params.get("regime_break_threshold", 0.015) or 0.015)
    repair_confirmation_enabled = 1 if bool(params.get("repair_confirmation_enabled", True)) else 0
    repair_confirmation_window = int(params.get("repair_confirmation_window", 6) or 6)
    repair_confirmation_rebound_pct = float(params.get("repair_confirmation_rebound_pct", 0.008) or 0.008)
    repair_confirmation_rsi_reclaim = float(params.get("repair_confirmation_rsi_reclaim", 24.0) or 24.0)
    liquidity_confirmation_enabled = 1 if bool(params.get("liquidity_confirmation_enabled", True)) else 0
    liquidity_window = int(params.get("liquidity_window", 8) or 8)
    liquidity_volume_floor_ratio = float(params.get("liquidity_volume_floor_ratio", 0.8) or 0.8)
    structure_confirmation_enabled = 1 if bool(params.get("structure_confirmation_enabled", True)) else 0
    structure_window = int(params.get("structure_window", 4) or 4)
    structure_close_location_min = float(params.get("structure_close_location_min", 0.55) or 0.55)
    structure_body_return_min = float(params.get("structure_body_return_min", 0.0015) or 0.0015)
    mean_reversion_exit_min_hold_bars = int(params.get("mean_reversion_exit_min_hold_bars", 4) or 4)
    mean_reversion_exit_buffer = float(params.get("mean_reversion_exit_buffer", -0.002) or -0.002)
    max_hold_bars = int(params.get("max_hold_bars", 6) or 6)
    adverse_regime_exit_enabled = 1 if bool(params.get("adverse_regime_exit_enabled", True)) else 0
    adverse_noise_ceiling = float(params.get("adverse_noise_ceiling", noise_ceiling) or noise_ceiling)
    return (
        rsi_period,
        oversold,
        overbought,
        regime_filter_enabled,
        noise_filter_enabled,
        noise_window,
        noise_ceiling,
        bearish_regime_threshold,
        regime_break_threshold,
        repair_confirmation_enabled,
        repair_confirmation_window,
        repair_confirmation_rebound_pct,
        repair_confirmation_rsi_reclaim,
        liquidity_confirmation_enabled,
        liquidity_window,
        liquidity_volume_floor_ratio,
        structure_confirmation_enabled,
        structure_window,
        structure_close_location_min,
        structure_body_return_min,
        mean_reversion_exit_min_hold_bars,
        mean_reversion_exit_buffer,
        max_hold_bars,
        adverse_regime_exit_enabled,
        adverse_noise_ceiling,
    )


class _SingleRun:
    def __init__(
        self, code: str, rows: list[dict[str, Any]], strategy: str, params: dict[str, Any], return_trades: bool
    ):
        self.code = code
        self.rows = rows
        self.strategy = strategy
        self.params = params
        self.return_trades = return_trades
        self.initial = float(params.get("initial_capital", 100000) or 100000)
        self.commission = float(params.get("commission", 0.0003) or 0.0)
        self.closes = np.array([row["close"] for row in rows])
        self.volumes = np.array([row.get("volume", 0.0) for row in rows])

        explicit = float(params.get("slippage", 0.0) or 0.0)
        modeled = _compute_slippage_rate(self.closes, self.volumes, params, 0.0)
        self.total_cost = max(0.0, self.commission + (explicit if explicit > 0 else modeled))
        self.model = params.get("slippage_model")
        self.calculator = slippage_calculator(self.model)
        self.tradable = None
        if bool(params.get("tradability_filter", False)):
            self.tradable = _build_tradability_mask(
                closes=self.closes,
                volumes=self.volumes,
                code=code,
                is_st=bool(params.get("is_st", False)),
            )
        overrides = _has_execution_overrides(params)
        self.advanced = self.calculator is not None or self.tradable is not None or overrides

    def run(self) -> dict[str, Any]:
        strategy = self.strategy
        params = self.params
        runtime, mode = StrategyRegistry.create_runtime_strategy(strategy, params)
        if runtime is not None and (mode == "compiled_dsl" or params.get("use_daily_execution_replay")):
            return self._registered(runtime, required=True)
        if strategy == "buy_and_hold":
            return self._buy_and_hold()

        if strategy == "ma_cross":
            arguments = (self.closes, params.get("short_period", 5), params.get("long_period", 20))
            kernel = _backtest_ma_cross_with_trades_jit if self.return_trades else _backtest_ma_cross_jit
        elif strategy == "momentum":
            arguments = (self.closes, params.get("lookback", 20), params.get("threshold", 0.02))
            kernel = _backtest_momentum_jit
        elif strategy == "rsi":
            arguments = (self.closes, self.volumes, *_rsi_arguments(params))
            kernel = _backtest_rsi_jit
        else:
            # Registry fallbacks create a fresh strategy after the initial
            # semantic-mode probe, preserving stateful providers' behavior.
            runtime, _ = StrategyRegistry.create_runtime_strategy(strategy, params)
            if runtime is not None:
                return self._registered(runtime, required=False)
            return {"success": False, "error": f"Unknown strategy: {strategy}"}

        if self.advanced:
            masks = _build_strategy_masks(strategy, self.closes, params, volumes=self.volumes, klines=self.rows)
            if masks is None:
                return {"success": False, "error": "Insufficient data for strategy signals"}
            entry, exit_ = masks
            return self._replay(entry, exit_, events=None, annotate=True)
        return self._jit_result(kernel(*arguments, self.initial, self.total_cost))

    def _registered(self, runtime: Any, *, required: bool) -> dict[str, Any]:
        if hasattr(runtime, "generate_entry_exit_masks_from_klines"):
            masks = runtime.generate_entry_exit_masks_from_klines(self.rows)
        else:
            masks = runtime.generate_entry_exit_masks(self.closes, self.volumes)
        if not required and (masks is None or masks[0] is None):
            return {"success": False, "error": f"Unknown strategy: {self.strategy}"}
        entry, exit_ = masks
        events = None
        if hasattr(runtime, "generate_signal_events_from_klines"):
            events = runtime.generate_signal_events_from_klines(self.rows)
        elif hasattr(runtime, "generate_signal_events"):
            events = runtime.generate_signal_events(self.closes, self.volumes)
        return self._replay(entry, exit_, events=events, annotate=False)

    def _finish(self, data: dict[str, Any], equity: np.ndarray) -> dict[str, Any]:
        _finalize_backtest_payload(data, equity, params=self.params, closes=self.closes, volumes=self.volumes)
        return {"success": True, "data": data}

    def _replay(
        self, entry: np.ndarray, exit_: np.ndarray, *, events: list[dict[str, Any]] | None, annotate: bool
    ) -> dict[str, Any]:
        sim = _simulate_trades_from_masks(
            closes=self.closes,
            volumes=self.volumes,
            entry_mask=entry,
            exit_mask=exit_,
            initial_capital=self.initial,
            commission_rate=self.commission,
            slippage_calc=self.calculator,
            tradability_mask=self.tradable,
            return_trades=self.return_trades,
            klines=self.rows,
            params=self.params,
            signal_events=events,
        )
        data = {
            "code": self.code,
            "strategy": self.strategy,
            "initial_capital": self.initial,
            "final_capital": float(sim["final_capital"]),
            "total_return": float(sim["total_return"]),
            "max_drawdown": float(sim["max_drawdown"]),
            "sharpe_ratio": float(sim["sharpe_ratio"]),
            "trades_count": int(sim["trades_count"]),
            "win_rate": None if sim["win_rate"] is None else float(sim["win_rate"]),
            "avg_holding_days": None if sim.get("avg_holding_days") is None else float(sim["avg_holding_days"]),
            "turnover_proxy": None if sim.get("turnover_proxy") is None else float(sim["turnover_proxy"]),
            "params": self.params,
        }
        if self.return_trades:
            data["trades"] = sim.get("trades") or []
            data["fills"] = sim.get("fills") or []
        data["round_trip_positions"] = sim.get("round_trip_positions") or []
        data["closed_round_trip_count"] = int(sim.get("closed_round_trip_count") or 0)
        data["winning_round_trip_count"] = int(sim.get("winning_round_trip_count") or 0)
        data["execution_summary"] = dict(sim.get("execution_summary") or {})
        if annotate and self.calculator is not None:
            data["slippage_model"] = str(self.model).strip().lower()
        if annotate and self.tradable is not None:
            data["tradability_filter"] = True
            data["tradable_days"] = int(np.sum(self.tradable))
            data["total_days"] = int(len(self.tradable))
        return self._finish(data, sim["equity"])

    def _jit_result(self, result: tuple) -> dict[str, Any]:
        capital, total_return, drawdown, sharpe, trades, win_rate, equity = result[:7]
        data = {
            "code": self.code,
            "strategy": self.strategy,
            "initial_capital": self.initial,
            "final_capital": float(capital),
            "total_return": float(total_return),
            "max_drawdown": float(drawdown),
            "sharpe_ratio": float(sharpe),
            "trades_count": int(trades),
            "win_rate": float(win_rate),
            "params": self.params,
        }
        if self.strategy == "ma_cross" and self.return_trades:
            count, indices, signals, prices, shares, profits = result[7:]
            details = []
            for i in range(count):
                index = int(indices[i])
                row = self.rows[index]
                details.append(
                    {
                        "index": index,
                        "time": row.get("date", row.get("trade_date", "")),
                        "price": float(prices[i]),
                        "signal": int(signals[i]),
                        "shares": int(shares[i]),
                        "profit": float(profits[i]),
                    }
                )
            data["trades"] = details
        return self._finish(data, equity)

    def _buy_and_hold(self) -> dict[str, Any]:
        """The legacy fractional-share path includes both model and rate costs."""
        entry_idx = 0
        exit_idx = len(self.closes) - 1
        if self.tradable is not None:
            indices = np.where(self.tradable)[0]
            if len(indices) < 2:
                return {"success": False, "error": "No enough tradable days for buy_and_hold"}
            entry_idx, exit_idx = int(indices[0]), int(indices[-1])

        entry_price = float(self.closes[entry_idx])
        exit_price = float(self.closes[exit_idx])
        if self.calculator is not None:
            buy = self.calculator.calculate(
                price=entry_price,
                volume=float(self.volumes[entry_idx]) if entry_idx < len(self.volumes) else 0.0,
                order_size=float(self.initial / max(entry_price, 1e-8)),
                is_buy=True,
            )
            entry_price = float(buy.get("execution_price", entry_price))
            sell = self.calculator.calculate(
                price=exit_price,
                volume=float(self.volumes[exit_idx]) if exit_idx < len(self.volumes) else 0.0,
                order_size=float(self.initial / max(entry_price, 1e-8)),
                is_buy=False,
            )
            exit_price = float(sell.get("execution_price", exit_price))

        buy_price = entry_price * (1 + self.total_cost)
        shares = self.initial / buy_price if buy_price > 0 else 0.0
        capital = shares * exit_price * (1 - self.total_cost)
        total_return = (capital - self.initial) / self.initial
        equity = shares * self.closes
        peak = np.maximum.accumulate(equity)
        drawdown = (peak - equity) / peak
        data = {
            "code": self.code,
            "strategy": self.strategy,
            "initial_capital": self.initial,
            "final_capital": float(capital),
            "total_return": float(total_return),
            "max_drawdown": float(np.max(drawdown)),
            "sharpe_ratio": 0.0,
            "trades_count": 1,
            "win_rate": 1.0 if total_return > 0 else 0.0,
            "avg_holding_days": float(max(1, exit_idx - entry_idx)),
            "turnover_proxy": float(((shares * buy_price) + (shares * exit_price)) / self.initial)
            if self.initial > 0
            else 0.0,
        }
        if self.tradable is not None:
            data.update(tradability_filter=True, entry_index=entry_idx, exit_index=exit_idx)
        if self.calculator is not None:
            data["slippage_model"] = str(self.model).strip().lower()
        return self._finish(data, equity)


def run_backtest(
    code: str,
    klines: List[Union[Dict[str, Any], Any]],
    strategy: str = "ma_cross",
    params: Optional[Dict[str, Any]] = None,
    return_trades: bool = False,
) -> Dict[str, Any]:
    try:
        rows = single_history(code, klines)
    except InvalidHistory as exc:
        return exc.response
    return _SingleRun(code, rows, strategy, params or {}, return_trades).run()
