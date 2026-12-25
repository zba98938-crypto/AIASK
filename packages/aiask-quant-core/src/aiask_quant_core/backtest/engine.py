"""Public backtest API, parameter search and resampling analyses."""

from __future__ import annotations

from typing import List, Dict, Any, Optional, Union, Tuple as Tuple
import numpy as np

# Preserve legacy module imports alongside the public BacktestEngine API.
from aiask_quant_core.slippage import SlippageCalculator as SlippageCalculator
from .utils import (
    _ensure_dict_list,
    _compute_slippage_rate as _compute_slippage_rate,
    _resolve_slippage_model as _resolve_slippage_model,
    normalize_trade_date as normalize_trade_date,
    duplicate_trade_dates as duplicate_trade_dates,
    align_klines_by_trade_date as align_klines_by_trade_date,
)
from .strategies import (
    _backtest_ma_cross_jit as _backtest_ma_cross_jit,
    _backtest_ma_cross_with_trades_jit as _backtest_ma_cross_with_trades_jit,
    _backtest_momentum_jit as _backtest_momentum_jit,
    _backtest_rsi_jit as _backtest_rsi_jit,
)
from .single import run_backtest as _run_backtest
from .costs import (
    _ARRIVAL_PRICE_POLICY_BPS as _ARRIVAL_PRICE_POLICY_BPS,
    _CAPACITY_BUCKET_BPS as _CAPACITY_BUCKET_BPS,
    _POSITION_ASSUMPTION_PCT as _POSITION_ASSUMPTION_PCT,
)
from .metrics import _SLIPPAGE_NOTE as _SLIPPAGE_NOTE, _summarize_portfolio_equity as _summarize_portfolio_equity
from ._engine_support import (
    _build_strategy_masks as _build_strategy_masks,
    _build_tradability_mask as _build_tradability_mask,
    _estimate_implementation_shortfall as _estimate_implementation_shortfall,
    _finalize_backtest_payload as _finalize_backtest_payload,
    _resolve_order_fill as _resolve_order_fill,
    _round_down_lot as _round_down_lot,
    _safe_float as _safe_float,
    _simulate_trades_from_masks as _simulate_trades_from_masks,
)
from .portfolio import (
    _build_buy_and_hold_masks as _build_buy_and_hold_masks,
    _build_portfolio_strategy_masks as _build_portfolio_strategy_masks,
    _normalize_portfolio_weight_scheme as _normalize_portfolio_weight_scheme,
    _resolve_portfolio_weights as _resolve_portfolio_weights,
    run_portfolio_backtest as _run_portfolio_backtest,
)


class BacktestEngine:
    """回测引擎"""

    @staticmethod
    def run_portfolio_backtest(
        market_data: Dict[str, List[Union[Dict[str, Any], Any]]],
        strategy: str = "ma_cross",
        params: Optional[Dict[str, Any]] = None,
        return_trades: bool = False,
    ) -> Dict[str, Any]:
        return _run_portfolio_backtest(market_data, strategy, params, return_trades)

    @staticmethod
    def run_backtest(
        code: str,
        klines: List[Union[Dict[str, Any], Any]],
        strategy: str = "ma_cross",
        params: Optional[Dict[str, Any]] = None,
        return_trades: bool = False,
    ) -> Dict[str, Any]:
        """运行回测"""
        return _run_backtest(code, klines, strategy, params, return_trades)

    @staticmethod
    def optimize_parameters(
        code: str,
        klines: List[Union[Dict[str, Any], Any]],
        strategy: str = "ma_cross",
        param_ranges: Optional[Dict[str, List]] = None,
    ) -> Dict[str, Any]:
        """参数优化（网格搜索）"""
        if not klines:
            return {"success": False, "error": "No kline data"}

        klines = _ensure_dict_list(klines)
        param_ranges = param_ranges or {}

        if strategy == "ma_cross":
            short_periods = param_ranges.get("short_period", [5, 10, 15])
            long_periods = param_ranges.get("long_period", [20, 30, 40])

            best_params = None
            best_metric = -float("inf")
            all_results = []

            for short in short_periods:
                for long in long_periods:
                    if short >= long:
                        continue
                    params = {
                        "initial_capital": 100000,
                        "commission": 0.0003,
                        "short_period": short,
                        "long_period": long,
                    }
                    result = BacktestEngine.run_backtest(code, klines, strategy, params)
                    if result["success"]:
                        data = result["data"]
                        metric = data["sharpe_ratio"] * (1 - data["max_drawdown"])
                        all_results.append(
                            {
                                "params": params,
                                "metric": metric,
                                "total_return": data["total_return"],
                                "sharpe_ratio": data["sharpe_ratio"],
                                "max_drawdown": data["max_drawdown"],
                            }
                        )
                        if metric > best_metric:
                            best_metric = metric
                            best_params = params

            return {
                "success": True,
                "data": {
                    "best_params": best_params,
                    "best_metric": best_metric,
                    "all_results": all_results,
                },
            }

        return {"success": False, "error": f"Parameter optimization not supported for strategy: {strategy}"}

    @staticmethod
    def monte_carlo_simulation(
        code: str,
        klines: List[Union[Dict[str, Any], Any]],
        strategy: str = "ma_cross",
        params: Optional[Dict[str, Any]] = None,
        runs: int = 1000,
        bootstrap_method: str = "normal",
    ) -> Dict[str, Any]:
        """蒙特卡洛模拟

        Args:
            bootstrap_method: 'normal' (正态分布) 或 'block' (Block Bootstrap，保留序列自相关)
        """
        if not klines:
            return {"success": False, "error": "No kline data"}

        klines = _ensure_dict_list(klines)
        params = params or {}
        closes = np.array([k["close"] for k in klines])

        returns = np.diff(closes) / closes[:-1]
        mean_return = np.mean(returns)
        std_return = np.std(returns)

        # Block Bootstrap 参数
        block_size = max(5, int(params.get("block_size", 20)))

        final_capitals = []
        max_drawdowns = []

        for _ in range(runs):
            if bootstrap_method == "block" and len(returns) >= block_size:
                # Block Bootstrap: 随机抽取连续块拼接，保留序列自相关
                n_blocks = max(1, len(returns) // block_size + 1)
                sim_parts = []
                for _ in range(n_blocks):
                    start = np.random.randint(0, max(1, len(returns) - block_size + 1))
                    sim_parts.append(returns[start : start + block_size])
                simulated_returns = np.concatenate(sim_parts)[: len(returns)]
            else:
                simulated_returns = np.random.normal(mean_return, std_return, len(returns))

            simulated_closes = closes[0] * np.cumprod(1 + simulated_returns)
            simulated_closes = np.insert(simulated_closes, 0, closes[0])

            simulated_klines = [{"close": float(c), "date": klines[i]["date"]} for i, c in enumerate(simulated_closes)]

            result = BacktestEngine.run_backtest(code, simulated_klines, strategy, params)
            if result["success"]:
                final_capitals.append(result["data"]["final_capital"])
                max_drawdowns.append(result["data"]["max_drawdown"])

        if not final_capitals:
            return {"success": False, "error": "Simulation failed"}

        final_capitals = np.array(final_capitals)
        max_drawdowns = np.array(max_drawdowns)

        return {
            "success": True,
            "data": {
                "runs": runs,
                "bootstrap_method": bootstrap_method,
                "best_case": float(np.max(final_capitals)),
                "worst_case": float(np.min(final_capitals)),
                "average": float(np.mean(final_capitals)),
                "median": float(np.median(final_capitals)),
                "confidence_95": float(np.percentile(final_capitals, 5)),
                "avg_drawdown": float(np.mean(max_drawdowns)),
                "max_drawdown": float(np.max(max_drawdowns)),
            },
        }

    @staticmethod
    def walk_forward_analysis(
        code: str,
        klines: List[Union[Dict[str, Any], Any]],
        strategy: str = "ma_cross",
        param_ranges: Optional[Dict[str, List]] = None,
        train_window: int = 250,
        test_window: int = 60,
    ) -> Dict[str, Any]:
        """Walk-Forward分析"""
        klines = _ensure_dict_list(klines)

        if len(klines) < train_window + test_window:
            return {"success": False, "error": "Insufficient data for walk-forward analysis"}

        segments = []
        capital = 100000

        i = 0
        while i + train_window + test_window <= len(klines):
            train_klines = klines[i : i + train_window]
            opt_result = BacktestEngine.optimize_parameters(code, train_klines, strategy, param_ranges)
            if not opt_result["success"]:
                break

            best_params = opt_result["data"]["best_params"]
            test_klines = klines[i + train_window : i + train_window + test_window]
            test_result = BacktestEngine.run_backtest(code, test_klines, strategy, best_params)

            if test_result["success"]:
                data = test_result["data"]
                segments.append(
                    {
                        "period": f"{test_klines[0]['date']} to {test_klines[-1]['date']}",
                        "params": best_params,
                        "return": data["total_return"],
                        "sharpe": data["sharpe_ratio"],
                        "max_drawdown": data["max_drawdown"],
                    }
                )
                capital *= 1 + data["total_return"]

            i += test_window

        if not segments:
            return {"success": False, "error": "Walk-forward analysis failed"}

        overall_return = (capital - 100000) / 100000

        return {
            "success": True,
            "data": {
                "segments": segments,
                "overall_return": overall_return,
                "final_capital": capital,
            },
        }


backtest_engine = BacktestEngine()
