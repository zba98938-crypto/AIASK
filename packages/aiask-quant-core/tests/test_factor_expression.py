import pandas as pd
import pytest

from aiask_quant_core.factor_expression import (
    compile_factor_expression,
    evaluate_compiled_factor,
    factor_formula,
)
from aiask_quant_core.factor_timing import compile_timing_experiment
from aiask_quant_core.backtest.mined_factor_strategy import MinedFactorTiming


def candidate(expression):
    return {
        "name": "test_factor",
        "hypothesis": "rank remains point-in-time",
        "expression_dsl": expression,
        "inputs": ["close"],
    }


def test_expanding_rank_is_prefix_only_and_tie_stable():
    source = pd.DataFrame({"close": [4.0, 1.0, 4.0, 7.0, 1.0, 25.0]})
    expected = [1.0, 0.5, 2.5 / 3, 1.0, 1.5 / 5, 1.0]
    core = compile_factor_expression(candidate("rank(close)"))
    assert evaluate_compiled_factor(core, source).tolist() == pytest.approx(expected)
    assert factor_formula(core)["rank_semantics"] == "expanding_percentile_v1"
    prefix = evaluate_compiled_factor(core, source.iloc[:4])
    extended = evaluate_compiled_factor(core, source)[0:4]
    assert prefix.tolist() == extended.tolist()


@pytest.mark.parametrize(
    "expression",
    [
        "delay(close, -1)",
        "ts_mean(close, 0)",
        "ts_std(close, volume)",
        "delay(close, 9999)",
        "ts_mean(close, 1.5)",
    ],
)
def test_invalid_window_contract_is_rejected_at_compile_time(expression):
    with pytest.raises(ValueError, match="factor_window"):
        compile_factor_expression(
            {"expression_dsl": expression, "inputs": ["close", "volume"]}
        )


def test_compiled_ast_tampering_is_rejected_before_evaluation():
    compiled = compile_factor_expression(candidate("close + 1"))
    compiled["compiled_code"] = compile("close + 2", "<tampered>", "eval")
    with pytest.raises(ValueError, match="factor_expression_changed"):
        evaluate_compiled_factor(compiled, pd.DataFrame({"close": [3.0]}))


def test_panel_temporal_features_do_not_cross_security_boundaries():
    index = pd.MultiIndex.from_product(
        [["d1", "d2"], ["A", "B"]], names=["date", "symbol"]
    )
    panel = pd.DataFrame({"close": [10.0, 100.0, 12.0, 110.0]}, index=index)
    compiled = compile_factor_expression(
        {"expression_dsl": "returns_1d", "inputs": ["returns_1d"]}
    )
    result = evaluate_compiled_factor(compiled, panel)
    assert result.loc[("d2", "A")] == pytest.approx(0.2)
    assert result.loc[("d2", "B")] == pytest.approx(0.1)


def test_mined_timing_strategy_rejects_unverified_or_undated_execution():
    with pytest.raises(ValueError, match="factor_execution_contract_invalid"):
        compile_timing_experiment({"factor_dsl": "close", "factor_execution": {}})
    strategy = MinedFactorTiming()
    with pytest.raises(ValueError, match="factor_dated_klines_required"):
        strategy.generate_signals([10.0, 11.0, 12.0])


def test_factor_call_identity_is_portable_across_supported_python_versions():
    payload = candidate("ts_mean(close, 2)")
    expected = (
        "Expression(body=Call(func=Name(id='ts_mean', ctx=Load()), "
        "args=[Name(id='close', ctx=Load()), Constant(value=2)]))"
    )
    assert compile_factor_expression(payload)["expression_ast"] == expected


def test_historical_factor_identity_requires_the_exact_legacy_formula():
    from aiask_quant_core.factor_evidence import (
        build_factor_evidence_identity,
        check_factor_evidence_identity,
    )

    compiled = compile_factor_expression(candidate("ts_mean(close, 2)"))
    legacy = dict(
        compiled,
        expression_ast=(
            "Expression(body=Call(func=Name(id='ts_mean', ctx=Load()), "
            "args=[Name(id='close', ctx=Load()), Constant(value=2)], keywords=[]))"
        ),
    )
    identity = build_factor_evidence_identity(
        legacy,
        codes=["600000"],
        horizon_days=10,
        lookback_bars=60,
        max_dates=60,
        min_cross_section=3,
    )
    outputs = dict(evidence_identity=identity, factor_key=identity["factor_key"])
    assert (
        check_factor_evidence_identity(outputs, lambda: compiled)["status"] == "bound"
    )
    changed = compile_factor_expression(candidate("ts_mean(close, 3)"))
    assert (
        check_factor_evidence_identity(outputs, lambda: changed)["reason"]
        == "factor_evidence_formula_mismatch"
    )
