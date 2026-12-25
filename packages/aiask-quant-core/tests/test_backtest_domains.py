"""Domain contracts at the execution boundaries of a backtest."""

from __future__ import annotations

import logging

import numpy as np
import pytest

from aiask_quant_core.backtest import BacktestEngine


@pytest.mark.parametrize(
    "code, is_st, expected",
    [
        ("SH600519", False, [True, False, False, True, False]),
        ("sz300001", False, [True, True, True, True, False]),
        ("688001", True, [True, False, False, False, False]),
    ],
)
def test_limit_and_suspension_filter_by_board(code, is_st, expected):
    from aiask_quant_core.backtest.validation import _build_tradability_mask

    mask = _build_tradability_mask(
        np.array([100.0, 110.0, 99.0, 104.0, 105.0]),
        np.array([2000, 2000, 2000, 2000, 0]),
        code=code,
        is_st=is_st,
    )

    assert mask.tolist() == expected


def test_empty_and_duplicate_histories_keep_distinct_errors():
    rows = [{"date": "2026-05-01"}, {"trade_date": "20260501"}]

    assert BacktestEngine.run_backtest("A", []) == {"success": False, "error": "No kline data"}
    assert BacktestEngine.run_backtest("A", rows) == {
        "success": False,
        "error": "duplicate_trade_dates",
        "code": "A",
        "duplicate_dates": ["20260501"],
    }
    assert BacktestEngine.run_portfolio_backtest({}) == {"success": False, "error": "No portfolio market data"}
    assert BacktestEngine.run_portfolio_backtest({"A": rows, "B": rows[:1]}) == {
        "success": False,
        "error": "duplicate_trade_dates:A:20260501",
    }


def test_benchmark_calendar_orders_sessions_and_rejects_gaps(caplog):
    from aiask_quant_core.backtest.benchmark import _extract_benchmark_returns

    params = {
        "benchmark_klines": [
            {"trade_date": "20260506", "close": 99},
            {"datetime": "2026-05-05T15:00:00", "close": 110},
            {"date": "2026-05-04", "close": 100},
            {"time": "2026-05-07 15:00", "close": "missing"},
        ]
    }
    days = ["20260504", "20260505", "20260506"]

    with caplog.at_level(logging.WARNING):
        ordered = _extract_benchmark_returns(params, 2, strategy_dates=days)
        incomplete = _extract_benchmark_returns(params, 3, strategy_dates=[*days, "20260507"])

    assert ordered.tolist() == [0.1, -0.1]
    assert incomplete is None
    record, retry = caplog.records
    assert record.name == "aiask_quant_core.backtest._engine_support"
    assert record.levelno == logging.WARNING
    assert record.msg == "swallowed %s and continued: %s"
    assert record.args[0] == "ValueError" and isinstance(record.args[1], ValueError)
    assert "missing" in retry.getMessage()


def test_metrics_exclude_flat_positions_and_preserve_unmeasurable_ratios():
    from aiask_quant_core.backtest.metrics import _attach_advanced_metrics, _compute_expectancy, _compute_profit_factor

    payload = {
        "initial_capital": 100.0,
        "final_capital": 102.0,
        "max_drawdown": 0.0,
        "round_trip_positions": [{"realized_pnl": value} for value in [5, 0, -2, 9]],
    }

    _attach_advanced_metrics(payload, np.array([100.0, 101.0, 102.0]), {"benchmark_returns": [np.nan, 0.01, 0.02]})

    assert _compute_profit_factor(payload) == 7.0
    assert _compute_expectancy(payload) == pytest.approx(4.0)
    assert payload["benchmark_return"] == 0.0302
    assert payload["excess_return"] == -0.0102
    assert payload["sortino_ratio"] is payload["calmar_ratio"] is payload["omega_ratio"] is None


def test_shortfall_override_keeps_estimated_costs_visible():
    from aiask_quant_core.backtest.costs import _estimate_implementation_shortfall

    total, source, costs, tradability, capacity = _estimate_implementation_shortfall(
        {"total_days": 4, "tradable_days": 3},
        {
            "max_position_pct": 0.25,
            "initial_capital": 20_000.0,
            "tradability_filter": True,
            "capacity_bucket": "mid",
            "implementation_shortfall_proxy": 19.0,
        },
        closes=np.array([10.0, 10.0, 10.0, 10.0]),
        volumes=np.array([50_000.0, 0.0, 50_000.0, 50_000.0]),
        explicit_slippage_rate=0.001,
        model_slippage_rate=0.002,
        market_impact_bps=3.0,
    )

    assert (total, source) == (19.0, "explicit_input")
    assert capacity["estimated_order_shares"] == 500
    assert capacity["capacity_penalty_bps"] == 27.0
    assert tradability["tradability_penalty_bps"] == 34.5
    assert costs["estimated_total_bps"] == 76.5
    assert costs["effective_slippage_bps"] == 10.0
