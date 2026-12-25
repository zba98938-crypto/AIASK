"""Shared-cash sizing, phase ordering, and portfolio event contracts."""

from __future__ import annotations

import numpy as np
import pytest

from aiask_quant_core.backtest import BacktestEngine, BuyAndHoldStrategy, StrategyRegistry


@pytest.mark.parametrize(
    "weight_map, expected, scheme",
    [
        ({"A": 3, "B": 1}, {"A": 0.6, "B": 0.25}, "target_weight_map"),
        ({"A": "bad", "B": -1}, {"A": 0.5, "B": 0.5}, "equal_weight"),
        ({"A": 1, "C": 4}, {"A": 0.6}, "target_weight_map"),
    ],
)
def test_weight_clipping_keeps_unused_cash(weight_map, expected, scheme):
    from aiask_quant_core.backtest.portfolio import _resolve_portfolio_weights

    params = {"target_weight_scheme": "target_weight_map", "target_weight_map": weight_map, "max_position_pct": 0.6}

    assert _resolve_portfolio_weights([" A ", "B"], params) == (expected, scheme, scheme)


class _ScaleOut(BuyAndHoldStrategy):
    @classmethod
    def name(cls):
        return "test_scale_out"

    def generate_entry_exit_masks_from_klines(self, rows):
        index = np.arange(len(rows))
        return index == 0, index == 3

    def generate_signal_events_from_klines(self, rows):
        return [{"signal": -1, "index": 1, "action": "reduce", "units": 0.5, "reason": "trim"}]


def _bars(volumes):
    return [
        {"date": f"2026-10-{day:02d}", "open": 5.0, "close": 10.0, "volume": volume}
        for day, volume in enumerate(volumes, 12)
    ]


def test_shared_cash_reduces_once_then_retries_a_capacity_limited_exit(monkeypatch):
    from aiask_quant_core.backtest.portfolio import run_portfolio_backtest

    monkeypatch.setitem(StrategyRegistry._strategies, _ScaleOut.name(), _ScaleOut)
    market = {
        "B": _bars([10_000, 10_000, 10_000, 10_000, 0, 1000, 10000]),
        "A": _bars([10_000] * 7),
    }
    params = {
        "market_ruleset": "ashare",
        "execution_price_policy": "next_open",
        "initial_capital": 20_400.0,
        "commission": 0.0,
        "capacity_participation_rate": 0.2,
    }

    result = run_portfolio_backtest(market, _ScaleOut.name(), params, True)
    summary = BacktestEngine.run_portfolio_backtest(market, _ScaleOut.name(), params, False)

    assert result["success"] and summary["success"]
    full = result["data"]
    assert summary["data"] == {key: value for key, value in full.items() if key not in {"fills", "trades"}}
    assert [(t["index"], t["code"], t.get("action"), t["shares"]) for t in full["trades"]] == [
        (1, "A", None, 1000),
        (1, "B", None, 1000),
        (2, "B", "reduce", 500),
        (2, "A", "reduce", 500),
        (4, "A", "exit", 500),
        (5, "B", "exit", 200),
        (6, "B", "exit", 300),
    ]
    assert full["trades"][2]["reason"] == "trim"
    assert full["trades"][0]["price"] == pytest.approx(10.0235)
    assert full["execution_summary"]["blocked_reason_counts"] == {"zero_volume": 1, "capacity_limited": 1}
    assert full["avg_holding_days"] == 4.0
    assert full["gross_exposure_curve"][-1] == full["net_exposure_curve"][-1] == 0.0
    assert full["cash_curve"][-1] == full["final_capital"]


def test_bad_alignment_and_single_active_weight_have_distinct_rejections():
    from aiask_quant_core.backtest.portfolio import run_portfolio_backtest

    rows = _bars([5000] * 5)
    weights = {"target_weight_scheme": "target_weight_map", "target_weight_map": {"A": 1}}

    short = run_portfolio_backtest({"A": rows, "B": rows[3:]}, "buy_and_hold", weights, False)
    single = run_portfolio_backtest({"A": rows, "B": rows}, "buy_and_hold", weights, False)

    assert short == {"success": False, "error": "Insufficient shared trading dates for portfolio backtest"}
    assert single == {"success": False, "error": "Portfolio backtest requires at least two weighted instruments"}
