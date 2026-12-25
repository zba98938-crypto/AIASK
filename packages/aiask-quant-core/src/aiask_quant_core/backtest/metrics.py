"""Balance-curve statistics and realized round-trip metrics."""

from __future__ import annotations

from typing import Any, Dict, Optional

import numpy as np

from .benchmark import attach_benchmark_metrics

_SLIPPAGE_NOTE = "JIT路径使用均值化滑点估算，实际交易成本可能偏高"


def _attach_equity_curve(payload: Dict[str, Any], equity: np.ndarray) -> None:
    """将按原有步长抽样的权益曲线和滑点标注附加到回测结果。"""
    eq = equity.tolist()
    step = max(1, len(eq) // 500)
    payload["equity_curve"] = eq[::step]
    payload["slippage_model_note"] = _SLIPPAGE_NOTE


def _attach_advanced_metrics(
    payload: Dict[str, Any], equity: np.ndarray, params: Optional[Dict[str, Any]] = None
) -> None:
    eq = np.asarray(equity, dtype=float)
    if eq.size < 2:
        payload.setdefault("annual_return", 0.0)
        payload.setdefault("annual_volatility", 0.0)
        payload.setdefault("sortino_ratio", 0.0)
        payload.setdefault("calmar_ratio", 0.0)
        payload.setdefault("omega_ratio", 0.0)
        payload.setdefault("benchmark_return", None)
        payload.setdefault("excess_return", None)
        payload.setdefault("information_ratio", None)
        return

    valid_prev = eq[:-1] > 0
    daily_returns = np.array([], dtype=float)
    if np.any(valid_prev):
        daily_returns = (eq[1:][valid_prev] - eq[:-1][valid_prev]) / eq[:-1][valid_prev]
        daily_returns = daily_returns[np.isfinite(daily_returns)]

    annual_return = 0.0
    final_capital = float(payload.get("final_capital") or 0.0)
    initial_capital = float(payload.get("initial_capital") or 0.0)
    if daily_returns.size > 0 and initial_capital > 0 and final_capital > 0:
        annual_return = float((final_capital / initial_capital) ** (252 / daily_returns.size) - 1)

    annual_volatility = float(np.std(daily_returns) * np.sqrt(252)) if daily_returns.size > 1 else 0.0
    risk_free_rate = 0.02
    downside = daily_returns[daily_returns < 0]
    downside_volatility = float(np.std(downside) * np.sqrt(252)) if downside.size > 0 else 0.0
    if downside_volatility > 0:
        sortino_ratio = (annual_return - risk_free_rate) / downside_volatility
    else:
        sortino_ratio = None if annual_return > risk_free_rate else 0.0

    max_drawdown = abs(float(payload.get("max_drawdown") or 0.0))
    calmar_ratio = annual_return / max_drawdown if max_drawdown > 0 else (None if annual_return > 0 else 0.0)

    gains = float(np.clip(daily_returns, 0, None).sum()) if daily_returns.size > 0 else 0.0
    losses = float(np.clip(-daily_returns, 0, None).sum()) if daily_returns.size > 0 else 0.0
    omega_ratio = gains / losses if losses > 0 else (None if gains > 0 else 0.0)

    payload["annual_return"] = round(float(annual_return), 6)
    payload["annual_volatility"] = round(float(annual_volatility), 6)
    payload["sortino_ratio"] = None if sortino_ratio is None else round(float(sortino_ratio), 6)
    payload["calmar_ratio"] = None if calmar_ratio is None else round(float(calmar_ratio), 6)
    payload["omega_ratio"] = None if omega_ratio is None else round(float(omega_ratio), 6)

    attach_benchmark_metrics(payload, daily_returns, params)


def _compute_profit_factor(payload: Dict[str, Any]) -> float | None:
    """从 round_trip_positions 计算利润因子 (gross_profit / gross_loss)。"""
    round_trips = list(payload.get("round_trip_positions") or [])
    if not round_trips:
        # Preserve numeric validation of legacy payloads without a PnL ledger.
        float(payload.get("win_rate") or 0.0)
        int(payload.get("trades_count") or 0)
        return 0.0

    gross_profit = 0.0
    gross_loss = 0.0
    for rt in round_trips:
        pnl = float(rt.get("realized_pnl") or 0.0)
        if pnl > 0:
            gross_profit += pnl
        elif pnl < 0:
            gross_loss += abs(pnl)

    if gross_loss <= 0:
        return None if gross_profit > 0 else 0.0
    return gross_profit / gross_loss


def _compute_expectancy(payload: Dict[str, Any]) -> float:
    """计算期望值 = avg_win * win_rate - avg_loss * (1 - win_rate)。"""
    round_trips = list(payload.get("round_trip_positions") or [])
    if not round_trips:
        return 0.0

    wins = [float(rt.get("realized_pnl") or 0.0) for rt in round_trips if float(rt.get("realized_pnl") or 0.0) > 0]
    losses = [
        abs(float(rt.get("realized_pnl") or 0.0)) for rt in round_trips if float(rt.get("realized_pnl") or 0.0) < 0
    ]

    total = len(wins) + len(losses)
    if total <= 0:
        return 0.0

    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    win_rate = len(wins) / total

    return avg_win * win_rate - avg_loss * (1 - win_rate)


def _summarize_portfolio_equity(equity: np.ndarray, initial_capital: float) -> tuple[float, float, float]:
    final_capital = float(equity[-1]) if equity.size else float(initial_capital)
    total_return = (final_capital - initial_capital) / initial_capital if initial_capital > 0 else 0.0

    max_dd, sharpe = equity_risk(equity, finite_only=True)
    return final_capital, float(total_return), float(max_dd), float(sharpe)


def equity_risk(equity: np.ndarray, *, finite_only: bool) -> tuple[float, float]:
    """Portfolio Sharpe historically excludes non-finite returns. Daily replay retains them."""
    max_dd = 0.0
    if equity.size:
        peak = float(equity[0])
        for value in equity:
            if value > peak:
                peak = float(value)
            if peak > 0:
                drawdown = (peak - float(value)) / peak
                if drawdown > max_dd:
                    max_dd = drawdown

    sharpe = 0.0
    if equity.size > 1:
        prev = equity[:-1]
        curr = equity[1:]
        valid = prev > 0
        if np.any(valid):
            returns = (curr[valid] - prev[valid]) / prev[valid]
            if finite_only:
                returns = returns[np.isfinite(returns)]
            if returns.size > 1:
                std = float(np.std(returns))
                if std > 0:
                    annual_ret = float(np.mean(returns)) * 252.0
                    annual_std = std * np.sqrt(252.0)
                    sharpe = float((annual_ret - 0.02) / annual_std)
    return float(max_dd), float(sharpe)
