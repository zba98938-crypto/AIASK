"""SC 月差研究的安全转换、绩效和行情投影。"""
from __future__ import annotations

import math
import numpy as np
import pandas as pd
from typing import Any


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _annualized_return(equity: pd.Series) -> float:
    if equity.empty:
        return 0.0
    initial = _safe_float(equity.iloc[0], 0.0)
    final = _safe_float(equity.iloc[-1], 0.0)
    if initial <= 0 or final <= 0:
        return -1.0
    periods = max(len(equity), 1)
    return float((final / initial) ** (252.0 / periods) - 1.0)


def _sharpe_ratio(returns: pd.Series, annualization: float = 252.0) -> float:
    series = pd.Series(returns).replace([np.inf, -np.inf], np.nan).dropna()
    if len(series) < 2:
        return 0.0
    std = float(series.std(ddof=1) or 0.0)
    if std <= 1e-12:
        return 0.0
    return float(series.mean() / std * math.sqrt(annualization))


def _max_drawdown(equity: pd.Series) -> float:
    if equity.empty:
        return 0.0
    running_peak = equity.cummax().replace(0.0, np.nan)
    drawdown = equity.div(running_peak).replace([np.inf, -np.inf], np.nan) - 1.0
    return float(drawdown.min(skipna=True) or 0.0)


def _trade_win_rate(trades: list[dict[str, Any]]) -> float:
    closed = [trade for trade in trades if trade.get("status") == "closed"]
    if not closed:
        return 0.0
    wins = sum(1 for trade in closed if _safe_float(trade.get("net_pnl")) > 0)
    return float(wins / len(closed))


def _forward_sharpe_5d(forward_returns: pd.Series) -> float:
    return _sharpe_ratio(forward_returns, annualization=252.0 / 5.0)


def _round_dict_values(payload: dict[str, Any], *, digits: int = 6) -> dict[str, Any]:
    rounded: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(value, float):
            rounded[key] = round(value, digits)
        elif isinstance(value, dict):
            rounded[key] = _round_dict_values(value, digits=digits)
        elif isinstance(value, list):
            rounded[key] = [
                _round_dict_values(item, digits=digits) if isinstance(item, dict) else round(item, digits) if isinstance(item, float) else item
                for item in value
            ]
        else:
            rounded[key] = value
    return rounded


def _to_ohlcv_projection(series: pd.Series) -> pd.DataFrame:
    close = pd.Series(series).astype(float)
    open_ = close.shift(1).fillna(close)
    high = pd.concat([open_, close], axis=1).max(axis=1)
    low = pd.concat([open_, close], axis=1).min(axis=1)
    return pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": np.full(len(close), 1.0),
        }
    )
