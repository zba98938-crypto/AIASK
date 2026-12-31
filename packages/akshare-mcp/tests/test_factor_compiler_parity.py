"""Verify the host and standalone compilers against the same market history."""

import pandas as pd
import pytest

from aiask_quant_core.factor_expression import (
    compile_factor_expression,
    evaluate_compiled_factor,
    factor_formula,
)
from akshare_mcp.services.factor_candidate_compiler import (
    compile_factor_candidate,
    evaluate_compiled_factor as evaluate_candidate,
)


def candidate(expression):
    return {
        "name": "test_factor",
        "hypothesis": "rank remains point-in-time",
        "expression_dsl": expression,
        "inputs": ["close"],
    }


def test_expanding_rank_is_prefix_only_and_tie_stable_across_compilers():
    source = pd.DataFrame({"close": [4.0, 1.0, 4.0, 7.0, 1.0, 25.0]})
    expected = [1.0, 0.5, 2.5 / 3, 1.0, 1.5 / 5, 1.0]
    core = compile_factor_expression(candidate("rank(close)"))
    host = compile_factor_candidate(candidate("rank(close)"))
    assert evaluate_compiled_factor(core, source).tolist() == pytest.approx(expected)
    assert evaluate_candidate(host, source).tolist() == pytest.approx(expected)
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
    with pytest.raises(ValueError, match="factor_window"):
        compile_factor_candidate(
            {
                "name": "test_factor",
                "hypothesis": "invalid window rejected",
                "expression_dsl": expression,
                "inputs": ["close", "volume"],
            }
        )


def test_factor_call_identity_is_portable_across_supported_python_versions():
    payload = candidate("ts_mean(close, 2)")
    expected = (
        "Expression(body=Call(func=Name(id='ts_mean', ctx=Load()), "
        "args=[Name(id='close', ctx=Load()), Constant(value=2)]))"
    )
    assert compile_factor_expression(payload)["expression_ast"] == expected
    assert compile_factor_candidate(payload)["expression_ast"] == expected
