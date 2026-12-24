from __future__ import annotations

from strategy_factory.application.backtest_report import (
    compact_backtest_metric_payload,
    summarize_numeric_series,
)


def test_summarize_numeric_series_keeps_source_point_count_and_measured_range():
    assert summarize_numeric_series([10, "invalid", None, 20]) == {
        "points": 4,
        "first": 10.0,
        "last": 20.0,
        "min": 10.0,
        "max": 20.0,
    }


def test_compact_backtest_metric_payload_preserves_contract_and_bounds_detail():
    assumptions = {"rules": {"cost_bps": 8}, "missing": ["commission"]}
    result = compact_backtest_metric_payload(
        {
            "status": "ok",
            "equity_curve": [100, 103, 101],
            "trades": [{"symbol": "600519"}],
            "labels": list(range(20)),
            "backtest_assumptions": assumptions,
            "runner": {"engine": "cpu", "empty": []},
        }
    )

    assert result == {
        "status": "ok",
        "labels": list(range(16)),
        "labels_count": 20,
        "backtest_assumptions": assumptions,
        "runner": {"engine": "cpu"},
        "equity_curve_summary": {
            "points": 3,
            "first": 100.0,
            "last": 101.0,
            "min": 100.0,
            "max": 103.0,
        },
    }
    assert "trades" not in result
    result["backtest_assumptions"]["rules"]["cost_bps"] = 12
    assert assumptions["rules"]["cost_bps"] == 8
