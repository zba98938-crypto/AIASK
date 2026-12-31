from __future__ import annotations

import pandas as pd
import pytest

from akshare_mcp.services.factor_candidate_compiler import (
    compile_factor_candidate,
    evaluate_compiled_factor,
)


def _candidate(expression: str) -> dict[str, object]:
    return {
        "name": "point_in_time_rank",
        "hypothesis": "ranking is stable as the dataset grows",
        "expression_dsl": expression,
        "inputs": ["close"],
    }


def _market_frame(close: list[float], index: pd.Index) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": [100.0] * len(close),
            "amount": [1000.0] * len(close),
        },
        index=index,
    )


def test_rank_is_prefix_stable_when_future_prices_are_appended() -> None:
    compiled = compile_factor_candidate(_candidate("rank(close)"))
    prior = _market_frame([10.0, 30.0, 20.0, 40.0], pd.date_range("2026-01-01", periods=4))
    extended = _market_frame([10.0, 30.0, 20.0, 40.0, 5.0, 100.0], pd.date_range("2026-01-01", periods=6))

    before = evaluate_compiled_factor(compiled, prior)
    after = evaluate_compiled_factor(compiled, extended).iloc[: len(prior)]

    pd.testing.assert_series_equal(before, after)


def test_cs_rank_is_explicit_and_ranks_within_each_date() -> None:
    compiled = compile_factor_candidate(_candidate("cs_rank(close)"))
    index = pd.MultiIndex.from_tuples(
        [
            (pd.Timestamp("2026-01-02"), "A"),
            (pd.Timestamp("2026-01-02"), "B"),
            (pd.Timestamp("2026-01-05"), "A"),
            (pd.Timestamp("2026-01-05"), "B"),
        ],
        names=["session", "symbol"],
    )
    frame = _market_frame([10.0, 20.0, 30.0, 15.0], index)

    result = evaluate_compiled_factor(compiled, frame)

    assert result.tolist() == pytest.approx([0.5, 1.0, 1.0, 0.5])


def test_cs_rank_refuses_a_single_security_time_series() -> None:
    compiled = compile_factor_candidate(_candidate("cs_rank(close)"))
    frame = _market_frame([10.0, 20.0], pd.date_range("2026-01-01", periods=2))

    with pytest.raises(ValueError, match="requires a date/security MultiIndex"):
        evaluate_compiled_factor(compiled, frame)

def test_panel_temporal_features_do_not_cross_security_boundaries() -> None:
    compiled = compile_factor_candidate(_candidate("cs_rank(returns_1d)"))
    index = pd.MultiIndex.from_tuples(
        [
            (pd.Timestamp("2026-01-02"), "A"),
            (pd.Timestamp("2026-01-02"), "B"),
            (pd.Timestamp("2026-01-05"), "A"),
            (pd.Timestamp("2026-01-05"), "B"),
        ],
        names=["session", "symbol"],
    )
    frame = _market_frame([10.0, 20.0, 20.0, 10.0], index)

    result = evaluate_compiled_factor(compiled, frame)

    assert result.isna().tolist() == [True, True, False, False]
    assert result.iloc[2:].tolist() == pytest.approx([1.0, 0.5])
