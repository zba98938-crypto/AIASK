"""The public engine routes JIT, daily execution, and registered strategy contracts."""

from __future__ import annotations

import logging

import numpy as np
import pytest

from aiask_quant_core.backtest import BacktestEngine, BuyAndHoldStrategy, StrategyRegistry, backtest_engine
from aiask_quant_core.backtest.engine import _build_strategy_masks


@pytest.fixture
def bars():
    prices = [10.0, 10.0, 9.0, 8.0, 9.0, 11.0, 12.0, 11.0, 10.0, 9.0, 8.0, 10.0, 12.0, 11.0, 10.0]
    return [
        {
            "date": f"2025-01-{i + 1:02d}",
            "close": p,
            "open": p - 0.25,
            "low": p - 0.5,
            "high": p + 0.5,
            "volume": 1_000_000,
        }
        for i, p in enumerate(prices)
    ]


@pytest.mark.parametrize(
    "strategy, capital, count",
    [
        ("ma_cross", 6810.4618, 4),
        ("momentum", 6243.6337, 4),
        ("rsi", 10000.0, 0),
        ("buy_and_hold", 9994.001799460162, 1),
    ],
)
def test_legacy_execution_keeps_strategy_specific_trade_detail(bars, strategy, capital, count):
    from aiask_quant_core.backtest.single import run_backtest

    params = {"initial_capital": 10_000.0, "long_period": 3, "short_period": 2, "lookback": 2, "rsi_period": 3}

    result = run_backtest("A", bars, strategy, params, True)

    assert result == backtest_engine.run_backtest("A", bars, strategy, params, True)
    data = result["data"]
    assert data["final_capital"] == pytest.approx(capital)
    assert data["trades_count"] == count
    assert "fills" not in data
    if strategy == "ma_cross":
        assert [(trade["index"], trade["shares"]) for trade in data["trades"]] == [
            (6, 833),
            (9, 833),
            (13, 681),
            (14, 681),
        ]
    else:
        assert "trades" not in data


def test_daily_replay_of_buy_and_hold_executes_on_next_session(bars):
    from aiask_quant_core.backtest.single import run_backtest

    result = run_backtest(
        "A", bars, "buy_and_hold", {"use_daily_execution_replay": True, "initial_capital": 10000.0}, True
    )

    assert [(trade["index"], trade["shares"]) for trade in result["data"]["trades"]] == [(1, 999), (14, 999)]
    assert result["data"]["round_trip_positions"][0]["exit_reason"] == "final_exit"


def test_compiled_dsl_takes_precedence_over_builtin_and_keeps_event_reasons(bars):
    from aiask_quant_core.backtest.single import run_backtest

    params = {
        "dsl": {
            "entry": {"any": [{"op": "gt", "left": {"field": "close"}, "right": {"field": "open"}}]},
            "exit": {"any": [{"op": "lt", "left": {"field": "close"}, "right": {"field": "open"}}]},
        },
        "trade_start_index": 3,
        "risk_rules": {"max_holding_days": 2},
        "execution_price_policy": "next_open",
    }

    result = run_backtest("A", bars, "ma_cross", params, True)

    buy, sell = result["data"]["fills"][:2]
    assert (buy["signal_index"], buy["index"], buy["price_source"]) == (3, 4, "next_session_open")
    assert (sell["signal_index"], sell["index"], sell["reason"]) == (5, 6, "time_stop")


class _CloseOnly(BuyAndHoldStrategy):
    @classmethod
    def name(cls):
        return "test_close_only"

    def generate_entry_exit_masks_from_klines(self, rows):
        raise ValueError("requires close arrays")


def test_mask_adapter_logs_ohlcv_failure_and_uses_array_fallback(monkeypatch, caplog, bars):
    monkeypatch.setitem(StrategyRegistry._strategies, _CloseOnly.name(), _CloseOnly)

    with caplog.at_level(logging.WARNING):
        entry, exits = _build_strategy_masks(
            _CloseOnly.name(), np.array([row["close"] for row in bars]), {}, klines=bars
        )

    assert np.flatnonzero(entry).tolist() == [0]
    assert not np.any(exits)
    (record,) = caplog.records
    assert record.name == "aiask_quant_core.backtest._engine_support"
    assert record.funcName == "_build_strategy_masks"
    assert record.levelno == logging.WARNING
    assert record.args[0] == "ValueError" and isinstance(record.args[1], ValueError)
    assert record.getMessage() == "swallowed ValueError and continued: requires close arrays"


def test_unknown_strategy_does_not_report_a_cash_only_run(bars):
    assert BacktestEngine.run_backtest("A", bars, "not_registered") == {
        "success": False,
        "error": "Unknown strategy: not_registered",
    }
