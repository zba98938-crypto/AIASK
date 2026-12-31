"""Bounded factor expressions shared by validation and native strategy execution."""

from __future__ import annotations

import ast
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
import operator
import sys
from typing import Any

import numpy as np
import pandas as pd


SUPPORTED_FACTOR_FIELDS = {
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    "returns_1d",
    "return_5d",
    "return_20d",
    "momentum_20d",
    "momentum_60d",
    "volatility_20d",
    "volume_ratio_5_20",
}

SUPPORTED_FACTOR_FUNCTIONS = {
    "abs",
    "clip",
    "delta",
    "delay",
    "log1p",
    "max",
    "min",
    "rank",
    "sign",
    "ts_mean",
    "ts_rank",
    "ts_std",
    "zscore",
}

_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub)
_ALLOWED_NODE_TYPES = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.Call,
    ast.Name,
    ast.Load,
    ast.Constant,
)

# Bound parser work as well as the final score.  The score gate is a product
# quality signal; these hard limits prevent a syntactically valid but enormous
# expression from consuming unbounded CPU or recursion during validation.
MAX_NODE_COUNT = 200
# Binary expressions are left-associated by Python's parser, so a legitimate
# expression with roughly twenty terms already reaches depth 21.  Keep enough
# headroom for normal factor formulas while still bounding pathological input.
MAX_DEPTH = 64


@dataclass
class _CompilerStats:
    node_count: int = 0
    max_depth: int = 0
    call_count: int = 0
    binary_op_count: int = 0
    unary_op_count: int = 0


def dump_factor_expression(tree: ast.Expression, *, legacy: bool = False) -> str:
    """Use one representation for the numeric DSL on Python 3.12 and 3.13.

    Only Call has optional lists in this grammar. Generate the original 3.12
    spelling from the validated tree when checking an existing v1 receipt.
    Never edit a string supplied by an evidence producer.
    """
    if sys.version_info >= (3, 13):
        return ast.dump(tree, include_attributes=False, show_empty=legacy)
    value = ast.dump(tree, include_attributes=False)
    if legacy:
        return value
    return value.replace(", args=[]", "").replace(", keywords=[]", "")


def _series_like(value: Any, index: pd.Index) -> pd.Series:
    if isinstance(value, pd.Series):
        return value.astype(float)
    if np.isscalar(value):
        return pd.Series(float(value), index=index, dtype=float)
    arr = np.asarray(value, dtype=float)
    if arr.ndim == 0:
        return pd.Series(float(arr), index=index, dtype=float)
    if len(arr) != len(index):
        raise ValueError("series length mismatch")
    return pd.Series(arr, index=index, dtype=float)


def _safe_window(value: Any, default: int = 20) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 252 or int(value) != value:
        raise ValueError("factor_window_must_be_integer_1_to_252")
    return int(value)


def build_factor_feature_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """构建编译器可用的标准字段帧。"""

    base = pd.DataFrame(index=frame.index)
    for field in ("open", "high", "low", "close", "volume", "amount"):
        series = pd.to_numeric(frame.get(field), errors="coerce") if field in frame else None
        if series is None:
            series = pd.Series(np.nan, index=frame.index, dtype=float)
        base[field] = series.astype(float)

    close = base["close"].replace(0.0, np.nan)
    panel = isinstance(base.index, pd.MultiIndex) and base.index.nlevels == 2
    if panel:
        by_symbol = base.groupby(level=1, sort=False)
        returns_1d = by_symbol["close"].pct_change()
        return_5d = by_symbol["close"].pct_change(5)
        return_20d = by_symbol["close"].pct_change(20)
        momentum_60d = by_symbol["close"].pct_change(60)
        volatility_20d = returns_1d.groupby(level=1, sort=False).transform(
            lambda values: values.rolling(20, min_periods=20).std() * np.sqrt(252)
        )
        volume = base["volume"]
        vol5 = by_symbol["volume"].transform(
            lambda values: values.replace(0.0, np.nan).rolling(5, min_periods=5).mean()
        )
        vol20 = by_symbol["volume"].transform(
            lambda values: values.replace(0.0, np.nan).rolling(20, min_periods=20).mean()
        )
    else:
        returns_1d = close.pct_change()
        return_5d = close.pct_change(5)
        return_20d = close.pct_change(20)
        momentum_60d = close.pct_change(60)
        volatility_20d = returns_1d.rolling(20, min_periods=20).std() * np.sqrt(252)
        volume = base["volume"]
        vol = volume.replace(0.0, np.nan)
        vol5 = vol.rolling(5, min_periods=5).mean()
        vol20 = vol.rolling(20, min_periods=20).mean()
    base["returns_1d"] = returns_1d
    base["return_5d"] = return_5d
    base["return_20d"] = return_20d
    base["momentum_20d"] = base["return_20d"]
    base["momentum_60d"] = momentum_60d
    base["volatility_20d"] = volatility_20d
    base["volume_ratio_5_20"] = vol5 / vol20
    return base


def _fn_abs(value: Any) -> Any:
    return np.abs(value)


def _fn_sign(value: Any) -> Any:
    return np.sign(value)


def _fn_log1p(value: Any) -> Any:
    series = value if isinstance(value, pd.Series) else np.asarray(value, dtype=float)
    return np.log1p(np.clip(series, a_min=-0.999999, a_max=None))


def _fn_delay(series: Any, periods: Any = 1) -> pd.Series:
    periods = _safe_window(periods, 1)
    return pd.Series(series).astype(float).shift(periods)


def _fn_delta(series: Any, periods: Any = 1) -> pd.Series:
    periods = _safe_window(periods, 1)
    s = pd.Series(series).astype(float)
    return s - s.shift(periods)


def _fn_ts_mean(series: Any, window: Any = 20) -> pd.Series:
    window = _safe_window(window, 20)
    return pd.Series(series).astype(float).rolling(window, min_periods=window).mean()


def _fn_ts_std(series: Any, window: Any = 20) -> pd.Series:
    window = _safe_window(window, 20)
    return pd.Series(series).astype(float).rolling(window, min_periods=window).std()


def _fn_rank(series: Any) -> pd.Series:
    s = pd.Series(series).astype(float)
    # Percentile of this observation in its own prefix, using average ranks
    # for ties. Ranking the full series leaks observations from later bars.
    seen: list[float] = []
    ranks = np.full(len(s), np.nan)
    for index, value in enumerate(s):
        if np.isfinite(value):
            left, right = bisect_left(seen, value), bisect_right(seen, value)
            seen.insert(right, value)
            ranks[index] = (1 + (left + right) / 2) / len(seen)
    return pd.Series(ranks, index=s.index)


def _rolling_rank(values: pd.Series) -> float:
    ranked = values.rank(pct=True)
    if ranked.empty:
        return np.nan
    return float(ranked.iloc[-1])


def _fn_ts_rank(series: Any, window: Any = 20) -> pd.Series:
    window = _safe_window(window, 20)
    s = pd.Series(series).astype(float)
    return s.rolling(window, min_periods=window).apply(_rolling_rank, raw=False)


def _fn_zscore(series: Any, window: Any = 20) -> pd.Series:
    window = _safe_window(window, 20)
    s = pd.Series(series).astype(float)
    mean = s.rolling(window, min_periods=window).mean()
    std = s.rolling(window, min_periods=window).std().replace(0.0, np.nan)
    return (s - mean) / std


def _fn_clip(value: Any, lo: Any, hi: Any) -> Any:
    return np.clip(value, float(lo), float(hi))


def _fn_min(left: Any, right: Any) -> Any:
    return np.minimum(left, right)


def _fn_max(left: Any, right: Any) -> Any:
    return np.maximum(left, right)


_SAFE_FUNCTION_ENV = {
    "abs": _fn_abs,
    "clip": _fn_clip,
    "delta": _fn_delta,
    "delay": _fn_delay,
    "log1p": _fn_log1p,
    "max": _fn_max,
    "min": _fn_min,
    "rank": _fn_rank,
    "sign": _fn_sign,
    "ts_mean": _fn_ts_mean,
    "ts_rank": _fn_ts_rank,
    "ts_std": _fn_ts_std,
    "zscore": _fn_zscore,
}


def _validate_node(
    node: ast.AST,
    *,
    stats: _CompilerStats,
    fields: set[str],
    calls: set[str],
    unsupported_fields: set[str],
    unsupported_functions: set[str],
    depth: int = 0,
) -> None:
    stats.node_count += 1
    stats.max_depth = max(stats.max_depth, depth)

    if stats.node_count > MAX_NODE_COUNT:
        raise ValueError(f"formula exceeds {MAX_NODE_COUNT} AST nodes")
    if depth > MAX_DEPTH:
        raise ValueError(f"formula nests deeper than {MAX_DEPTH}")

    if not isinstance(node, _ALLOWED_NODE_TYPES):
        raise ValueError(f"unsupported AST node: {type(node).__name__}")

    if isinstance(node, ast.Expression):
        _validate_node(
            node.body,
            stats=stats,
            fields=fields,
            calls=calls,
            unsupported_fields=unsupported_fields,
            unsupported_functions=unsupported_functions,
            depth=depth + 1,
        )
        return

    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BINOPS):
            raise ValueError(f"unsupported binary operator: {type(node.op).__name__}")
        stats.binary_op_count += 1
        _validate_node(node.left, stats=stats, fields=fields, calls=calls, unsupported_fields=unsupported_fields, unsupported_functions=unsupported_functions, depth=depth + 1)
        _validate_node(node.right, stats=stats, fields=fields, calls=calls, unsupported_fields=unsupported_fields, unsupported_functions=unsupported_functions, depth=depth + 1)
        return

    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _ALLOWED_UNARYOPS):
            raise ValueError(f"unsupported unary operator: {type(node.op).__name__}")
        stats.unary_op_count += 1
        _validate_node(node.operand, stats=stats, fields=fields, calls=calls, unsupported_fields=unsupported_fields, unsupported_functions=unsupported_functions, depth=depth + 1)
        return

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("only simple function names are allowed")
        fn_name = str(node.func.id or "").strip()
        stats.call_count += 1
        calls.add(fn_name)
        if fn_name not in SUPPORTED_FACTOR_FUNCTIONS:
            unsupported_functions.add(fn_name)
        for arg in node.args:
            _validate_node(arg, stats=stats, fields=fields, calls=calls, unsupported_fields=unsupported_fields, unsupported_functions=unsupported_functions, depth=depth + 1)
        for kw in node.keywords:
            if kw.arg is None:
                raise ValueError("keyword expansion is not allowed")
            _validate_node(kw.value, stats=stats, fields=fields, calls=calls, unsupported_fields=unsupported_fields, unsupported_functions=unsupported_functions, depth=depth + 1)
        return

    if isinstance(node, ast.Name):
        name = str(node.id or "").strip()
        if name not in SUPPORTED_FACTOR_FIELDS and name not in SUPPORTED_FACTOR_FUNCTIONS:
            unsupported_fields.add(name)
        if name in SUPPORTED_FACTOR_FIELDS:
            fields.add(name)
        return

    if isinstance(node, ast.Constant):
        if not isinstance(node.value, (int, float)):
            raise ValueError("only numeric constants are allowed")


def _validate_window_arguments(tree: ast.Expression) -> None:
    """Reject windows that execution would otherwise clamp or reinterpret."""
    window_functions = {"delay", "delta", "ts_mean", "ts_rank", "ts_std", "zscore"}
    for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
        name = call.func.id if isinstance(call.func, ast.Name) else None
        if name not in window_functions:
            continue
        if call.keywords or len(call.args) > 2:
            raise ValueError("factor_window_arguments_invalid")
        if len(call.args) == 2:
            window = call.args[1]
            if (not isinstance(window, ast.Constant) or type(window.value) is not int
                    or not 1 <= window.value <= 252):
                raise ValueError("factor_window_must_be_integer_1_to_252")


def compile_factor_expression(candidate_payload: dict[str, Any]) -> dict[str, Any]:
    """Parse the normalized formula. The AST is data and never run as Python."""
    expression = str(candidate_payload.get("expression_dsl") or "").strip()
    if not expression:
        raise ValueError("expression_dsl is required")

    if len(expression) > 600:
        raise ValueError("factor_expression_too_long")
    tree = ast.parse(expression, mode="eval")
    _validate_window_arguments(tree)
    stats = _CompilerStats()
    fields: set[str] = set()
    calls: set[str] = set()
    unsupported_fields: set[str] = set()
    unsupported_functions: set[str] = set()

    _validate_node(
        tree,
        stats=stats,
        fields=fields,
        calls=calls,
        unsupported_fields=unsupported_fields,
        unsupported_functions=unsupported_functions,
        depth=0,
    )

    complexity_score = int(
        stats.node_count
        + stats.call_count * 2
        + stats.binary_op_count
        + stats.unary_op_count
        + stats.max_depth * 2
    )
    declared_inputs = [str(item).strip() for item in list(candidate_payload.get("inputs") or []) if str(item).strip()]
    missing_declared_inputs = [item for item in declared_inputs if item not in fields]
    undeclared_fields = [item for item in sorted(fields) if item not in declared_inputs]
    warnings: list[str] = []
    if missing_declared_inputs:
        warnings.append(f"declared_inputs_unused={missing_declared_inputs}")
    if undeclared_fields:
        warnings.append(f"undeclared_fields_detected={undeclared_fields}")

    return {
        "candidate": candidate_payload,
        "compiled_code": tree,
        "expression_ast": dump_factor_expression(tree),
        "referenced_fields": sorted(fields),
        "function_calls": sorted(calls),
        "unsupported_fields": sorted(unsupported_fields),
        "unsupported_functions": sorted(unsupported_functions),
        "declared_inputs": declared_inputs,
        "complexity": {
            "score": complexity_score,
            "node_count": stats.node_count,
            "max_depth": stats.max_depth,
            "call_count": stats.call_count,
            "binary_op_count": stats.binary_op_count,
            "unary_op_count": stats.unary_op_count,
        },
        "warnings": warnings,
        "valid": not unsupported_fields and not unsupported_functions and complexity_score <= 80,
        "degraded": bool(unsupported_fields or unsupported_functions or complexity_score > 80),
    }


_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _evaluate_node(node, fields, functions):
    def compute(child):
        return _evaluate_node(child, fields, functions)

    if isinstance(node, ast.Expression):
        return compute(node.body)
    if isinstance(node, ast.Name) and node.id in fields:
        return fields[node.id]
    if isinstance(node, ast.Constant) and type(node.value) in (int, float) and np.isfinite(float(node.value)):
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](compute(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        return _BINARY[type(node.op)](compute(node.left), compute(node.right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions:
        kwargs = {key.arg: compute(key.value) for key in node.keywords}
        if None in kwargs or len(kwargs) != len(node.keywords):
            raise ValueError("factor_invalid_keyword")
        return functions[node.func.id](*(compute(arg) for arg in node.args), **kwargs)
    raise ValueError("factor_unsupported_node")


def evaluate_compiled_factor(compiled: dict[str, Any], frame: pd.DataFrame, *, functions=None) -> pd.Series:
    """Interpret only validated numeric operations and the declared functions."""
    if not isinstance(compiled, dict) or compiled.get("compiled_code") is None:
        raise ValueError("compiled candidate missing compiled_code")
    if not compiled.get("valid"):
        raise ValueError(
            "refusing to evaluate an invalid compiled candidate: "
            f"unsupported_fields={compiled.get('unsupported_fields')} "
            f"unsupported_functions={compiled.get('unsupported_functions')} "
            f"complexity={(compiled.get('complexity') or {}).get('score')}"
        )
    tree = compiled["compiled_code"]
    if not isinstance(tree, ast.Expression) or dump_factor_expression(tree) != compiled["expression_ast"]:
        raise ValueError("factor_expression_changed")
    feature_frame = build_factor_feature_frame(frame)
    result = _evaluate_node(tree, feature_frame, functions or _SAFE_FUNCTION_ENV)
    series = _series_like(result, feature_frame.index)
    return pd.to_numeric(series, errors="coerce").astype(float)


def factor_formula(compiled: dict[str, Any]) -> dict[str, Any]:
    if not compiled.get("valid") or not compiled.get("expression_ast"):
        raise ValueError("factor_evidence_compile_invalid")
    formula = {
        "expression_ast": compiled["expression_ast"],
        "declared_inputs": sorted(set(compiled.get("declared_inputs") or [])),
        "referenced_fields": sorted(set(compiled.get("referenced_fields") or [])),
    }
    if "rank" in compiled["function_calls"]:
        formula["rank_semantics"] = "expanding_percentile_v1"
    return formula
