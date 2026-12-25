"""Resolve benchmark returns and compute relative performance on matching samples."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import numpy as np

from .utils import _ensure_dict_list, normalize_trade_date

logger = logging.getLogger("aiask_quant_core.backtest._engine_support")


def _returns_from_closes(closes: np.ndarray) -> np.ndarray:
    prev, curr = closes[:-1], closes[1:]
    mask = prev > 0
    returns = np.zeros(curr.shape[0], dtype=float)
    returns[mask] = (curr[mask] - prev[mask]) / prev[mask]
    return returns[np.isfinite(returns)]


def _extract_benchmark_returns(
    params: Optional[Dict[str, Any]],
    expected_len: int,
    *,
    strategy_dates: Optional[list[str]] = None,
) -> Optional[np.ndarray]:
    if not params or expected_len <= 0:
        return None
    raw = params.get("benchmark_returns")
    if isinstance(raw, (list, tuple, np.ndarray)):
        arr = np.asarray(raw, dtype=float)
        arr = arr[np.isfinite(arr)]
        return arr[-expected_len:] if arr.size else None

    bench_klines = params.get("benchmark_klines")
    if isinstance(bench_klines, list) and bench_klines:
        items = _ensure_dict_list(bench_klines)
        # Prefer calendar join when strategy dates are supplied.
        if strategy_dates:
            by_date: dict[str, float] = {}
            for row in items:
                day = normalize_trade_date(
                    row.get("date") or row.get("trade_date") or row.get("time") or row.get("datetime")
                )
                if not day:
                    continue
                try:
                    by_date[day] = float(row.get("close", 0) or 0)
                except (TypeError, ValueError) as _swallowed:
                    logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                    continue
            closes = []
            for day in strategy_dates:
                if day not in by_date:
                    return None  # incomplete calendar — do not silently mis-pair
                closes.append(by_date[day])
            closes_arr = np.asarray(closes, dtype=float)
            if closes_arr.size < 2:
                return None
            returns = _returns_from_closes(closes_arr)
            return returns if returns.size else None

        closes = np.array([float(k.get("close", 0) or 0) for k in items], dtype=float)
        if closes.size >= 2:
            returns = _returns_from_closes(closes)
            return returns[-expected_len:] if returns.size else None
    return None


def attach_benchmark_metrics(payload: dict[str, Any], daily_returns: np.ndarray, params: dict[str, Any] | None) -> None:
    benchmark_returns = _extract_benchmark_returns(params, daily_returns.size)
    if benchmark_returns is not None and benchmark_returns.size > 0 and daily_returns.size > 0:
        aligned = min(int(benchmark_returns.size), int(daily_returns.size))
        strat_slice = daily_returns[-aligned:]
        bench_slice = benchmark_returns[-aligned:]
        benchmark_return = float(np.prod(1 + bench_slice) - 1)
        strategy_return = float(np.prod(1 + strat_slice) - 1)
        excess_returns = strat_slice - bench_slice
        tracking_error = float(np.std(excess_returns) * np.sqrt(252)) if aligned > 1 else 0.0
        information_ratio = ((float(np.mean(excess_returns)) * 252) / tracking_error) if tracking_error > 0 else 0.0
        payload["benchmark_return"] = round(benchmark_return, 6)
        payload["excess_return"] = round(strategy_return - benchmark_return, 6)
        payload["information_ratio"] = round(float(information_ratio), 6)
    else:
        payload["benchmark_return"] = None
        payload["excess_return"] = None
        payload["information_ratio"] = None
