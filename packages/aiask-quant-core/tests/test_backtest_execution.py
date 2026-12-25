"""Order book constraints and the single-position replay ledger."""

from __future__ import annotations

import numpy as np
import pytest


@pytest.mark.parametrize(
    "requested, tradable, volume, cap, reason",
    [
        (0, False, 0, 0, "no_requested_shares"),
        (100, False, 0, 0, "not_tradable"),
        (100, True, 0, 0, "zero_volume"),
        (99, True, 1000, 0, "below_min_trade_lot"),
        (100, True, 1000, 0.09, "capacity_below_lot"),
    ],
)
def test_fill_rejection_precedence(requested, tradable, volume, cap, reason):
    from aiask_quant_core.backtest.execution import _resolve_order_fill

    fill = _resolve_order_fill(
        requested,
        index=0,
        volumes=np.array([volume]),
        tradability_mask=np.array([tradable]),
        lot_size=100,
        args={"capacity_participation_rate": cap},
    )

    assert fill["filled_shares"] == 0
    assert fill["rejected_shares"] == requested
    assert fill["blocked_reason"] == reason
    assert fill["capacity_limited"] is (reason == "capacity_below_lot")
    assert ("day_volume" in fill) is (requested > 0)


def test_daily_and_rolling_volume_caps_round_after_taking_the_minimum():
    from aiask_quant_core.backtest.execution import _resolve_order_fill

    fill = _resolve_order_fill(
        700,
        index=3,
        volumes=np.array([1000, 0, 2000, 3000, 999999]),
        tradability_mask=None,
        lot_size=100,
        args={"capacity_participation_rate": 0.2, "adv_ratio_limit": 0.225},
    )

    assert fill == {
        "requested_shares": 700,
        "filled_shares": 400,
        "rejected_shares": 300,
        "partial_fill": True,
        "blocked_reason": "capacity_limited",
        "day_volume": 3000.0,
        "rolling_adv_20": 2000.0,
        "actual_participation_rate": 0.133333,
        "actual_adv_ratio": 0.2,
        "adv_utilization": 0.8889,
        "capacity_limited": True,
        "execution_penalty_bps": 47.0,
        "capacity_penalty_bps": 45.0,
    }


def _replay(*, last_volume=100_000, exit_index=None, missing_open=None, events=None, detail=True, **params):
    from aiask_quant_core.backtest.simulation import _simulate_trades_from_masks

    closes = np.array([9.75, 10.0, 10.5, 11.0, 10.25, 10.75])
    rows = [{"trade_date": f"202610{index + 12:02d}", "open": price - 0.25} for index, price in enumerate(closes)]
    if missing_open is not None:
        rows[missing_open].pop("open")
    return _simulate_trades_from_masks(
        closes,
        np.array([100_000] * 5 + [last_volume]),
        entry_mask=np.array([True] + [False] * 5),
        exit_mask=np.arange(6) == exit_index,
        initial_capital=10_000.0,
        commission_rate=0.0,
        klines=rows,
        return_trades=detail,
        signal_events=events,
        params={"market_ruleset": "a_share", "execution_price_policy": "next_open", **params},
    )


def test_reduce_and_delayed_exit_keep_one_position_and_original_signal_times():
    events = [
        {"signal": -1, "index": 1, "action": "reduce", "units": 0.5, "reason": "trim"},
        {"signal": -1, "index": 2, "action": "exit", "reason": "stop"},
    ]
    result = _replay(exit_index=2, missing_open=3, events=events)

    assert [(f["signal_index"], f["index"], f["filled_shares"]) for f in result["fills"]] == [
        (0, 1, 1000),
        (1, 2, 500),
        (2, 3, 0),
        (3, 4, 500),
    ]
    assert result["execution_summary"]["blocked_reason_counts"] == {"missing_next_session_open": 1}
    assert result["closed_round_trip_count"] == result["winning_round_trip_count"] == 1
    (position,) = result["round_trip_positions"]
    assert (position["entry_time"], position["exit_time"], position["hold_days"]) == ("20261013", "20261016", 3)
    assert position["partial_exit_count"] == 1
    assert [(a["action"], a["reason"]) for a in position["exit_actions"]] == [("reduce", "trim"), ("exit", None)]
    assert result["avg_holding_days"] == 3.0
    assert result["win_rate"] == 1.0


@pytest.mark.parametrize(
    "last_volume, force, status, reason, remaining",
    [
        (0, True, "incomplete", "zero_volume", 1000),
        (1000, True, "incomplete", "final_exit_partial_fill", 800),
        (1000, False, "open_mark_to_market", "backtest_ended_with_open_position", 1000),
    ],
)
def test_open_and_blocked_final_positions_do_not_count_as_closed(last_volume, force, status, reason, remaining):
    result = _replay(last_volume=last_volume, force_liquidate_at_end=force, capacity_participation_rate=0.2)

    (position,) = result["round_trip_positions"]
    assert (position["status"], position["exit_reason"], position["remaining_qty"]) == (status, reason, remaining)
    assert result["win_rate"] is result["avg_holding_days"] is None
    assert result["closed_round_trip_count"] == 0
    if last_volume == 0:
        assert result["sharpe_ratio"] == 0.0
        assert "filled_order_count" not in result["execution_summary"]
        assert "signal_index" not in result["fills"][-1]
    elif force:
        # End-of-test liquidation uses close, outside the last daily mark.
        assert result["fills"][-1]["price"] == pytest.approx(10.75 * (1 - 0.00235 - 0.001))
        assert result["final_capital"] < result["equity"][-1]
    else:
        assert result["final_capital"] == result["equity"][-1]


def test_replay_keeps_position_and_fill_statistics_without_trade_details():
    result = _replay(exit_index=3, detail=False)

    assert result["fills"] is result["trades"] is None
    assert result["round_trip_positions"][0]["status"] == "closed"
    assert result["execution_summary"]["filled_order_count"] == result["trades_count"] == 2
