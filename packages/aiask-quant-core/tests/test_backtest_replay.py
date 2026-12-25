"""Fixed September sessions and complete results recorded on e77bc9f.

The JSON files are independent, immutable reference outputs. The hand-checked
amounts below explain the session, rounding and partial-liquidation boundaries.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aiask_quant_core.backtest import BacktestEngine, backtest_engine


def _bars(prices, volumes=None):
    sessions = [1, 2, 3, 4, 5, 8, 9, 10]
    return [
        {
            "date": f"2025-09-{sessions[index]:02d}",
            "open": price - 0.25,
            "close": price,
            "volume": volumes[index] if volumes else 1_000_000,
        }
        for index, price in enumerate(prices)
    ]


def _expected(name):
    fixture = Path(__file__).parent / "fixtures" / "backtest" / f"{name}.json"
    return json.loads(fixture.read_text(encoding="utf-8"))


@pytest.fixture
def market():
    return _bars([10.0, 10.25, 10.5, 10.75, 10.5, 10.25, 10.0, 10.25])


@pytest.mark.parametrize(
    "name, overrides, ending_cash",
    [
        ("next_open", {}, 9_261.55),
        ("high_cost", {"commission": 0.015, "slippage": 0.007}, 8_915.275),
        ("below_lot", {"initial_capital": 999.0}, 999.0),
    ],
)
def test_next_open_ledger_costs_and_daily_equity(market, name, overrides, ending_cash):
    params = {
        "initial_capital": 10_000.0,
        "commission": 0.001,
        "slippage": 0.002,
        "sell_tax_rate": 0.001,
        "market_ruleset": "cn_equity",
        "include_daily_equity": True,
        "execution_price_policy": "next_open",
        "lookback": 2,
        "benchmark_returns": [0.015, -0.02, 0.005, 0.02, -0.03, 0.01, 0.01],
        **overrides,
    }

    result = BacktestEngine.run_backtest("600519", market, "momentum", params, True)

    assert result == _expected(name)
    data = result["data"]
    assert data["daily_equity"][-1] == pytest.approx(ending_cash)
    if name == "below_lot":
        assert data["win_rate"] is None
        assert data["trades"] == data["round_trip_positions"] == []
        assert data["execution_summary"]["blocked_reason_counts"] == {"no_requested_shares": 2}
    else:
        assert [(f["signal_time"], f["time"]) for f in data["fills"]] == [
            ("2025-09-03", "2025-09-04"),
            ("2025-09-08", "2025-09-09"),
        ]
        (position,) = data["round_trip_positions"]
        assert (position["entry_qty"], position["exited_qty"], position["remaining_qty"]) == (900, 900, 0)


def test_shared_cash_weight_priority_and_partial_final_liquidation(market):
    second = _bars(
        [20.0, 19.5, 19.0, 19.75, 20.0, 20.5, 21.0, 21.5],
        [3_000, 5_000, 10_000, 10_000, 2_000, 700, 5_000, 500],
    )
    params = {
        "initial_capital": 20_000.0,
        "commission": 0.0005,
        "slippage_model": "fixed",
        "market_ruleset": "cn_equity",
        "include_daily_equity": True,
        "benchmark_klines": market,
        "target_weight_scheme": "target_weight_map",
        "target_weight_map": {"B": 3, "A": 2},
        "capacity_participation_rate": 0.2,
    }

    result = backtest_engine.run_portfolio_backtest({"A": market, "B": second}, "buy_and_hold", params, True)

    assert result == _expected("shared_cash")
    data = result["data"]
    assert [(t["code"], t["signal"] * t["shares"]) for t in data["trades"]] == [
        ("B", 600),
        ("A", 700),
        ("A", -700),
        ("B", -100),
        ("B", -100),
    ]
    # Only 100 shares fit each of B's two last-session sale attempts.
    assert data["daily_equity"][-1] == data["cash_curve"][-1] + 400 * 21.5
    assert data["benchmark_return"] == 0.025


def test_shared_cash_rejects_second_lot_after_impact():
    flat = _bars([10.0] * 4)
    params = {"initial_capital": 2_001.0, "commission": 0.0, "market_impact_bps": 10.0}

    result = BacktestEngine.run_portfolio_backtest({"B": flat, "A": flat}, "buy_and_hold", params, True)

    assert result == _expected("cash_after_costs")
    blocked = result["data"]["fills"][1]
    assert (blocked["code"], blocked["rejected_shares"], blocked["blocked_reason"]) == (
        "B",
        100,
        "cash_insufficient_after_slippage",
    )
