"""DSL 运算支持及节点引用的校验。"""
from __future__ import annotations

from typing import Any, Mapping

from .fields import (
    _EMPTY_VALUES,
    _SUPPORTED_DSL_BINARY_OPS,
    _SUPPORTED_DSL_COMPARE_OPS,
    _SUPPORTED_DSL_FIELDS,
    _SUPPORTED_DSL_INDICATORS,
    _as_dict,
    _as_list,
    _dedup_strings,
    _string,
)


def inspect_strategy_dsl_support(raw_dsl: Any) -> dict[str, Any]:
    unsupported_fields: set[str] = set()
    unsupported_indicators: set[str] = set()
    unsupported_compare_ops: set[str] = set()
    unsupported_binary_ops: set[str] = set()
    malformed_node_count = 0
    fallback_node_count = 0

    def _walk_expr(node: Any) -> None:
        nonlocal malformed_node_count, fallback_node_count
        if node in _EMPTY_VALUES:
            return
        if isinstance(node, (int, float)):
            return
        if isinstance(node, str):
            token = _string(node).lower()
            if token and token not in _SUPPORTED_DSL_FIELDS:
                try:
                    float(token)
                except Exception:
                    fallback_node_count += 1
            return
        if not isinstance(node, Mapping):
            malformed_node_count += 1
            return
        payload = dict(node)
        indicator = _string(payload.get("indicator")).lower()
        if indicator:
            if indicator not in _SUPPORTED_DSL_INDICATORS:
                unsupported_indicators.add(indicator)
            field_name = _string(payload.get("field") or payload.get("column")).lower()
            if field_name and field_name not in _SUPPORTED_DSL_FIELDS:
                unsupported_fields.add(field_name)
            return
        field_name = _string(payload.get("field") or payload.get("column")).lower()
        if field_name:
            if field_name not in _SUPPORTED_DSL_FIELDS:
                unsupported_fields.add(field_name)
            return
        if "value" in payload:
            return
        binary_payload = payload.get("binary") if isinstance(payload.get("binary"), Mapping) else None
        if binary_payload is not None:
            _walk_expr(binary_payload)
            return
        op = _string(payload.get("op")).lower()
        if op and ("left" in payload or "right" in payload):
            if op not in _SUPPORTED_DSL_BINARY_OPS:
                unsupported_binary_ops.add(op)
            _walk_expr(payload.get("left"))
            _walk_expr(payload.get("right"))
            return
        shorthand_binary_keys = [
            key for key in payload.keys() if _string(key).lower() in _SUPPORTED_DSL_BINARY_OPS
        ]
        if shorthand_binary_keys:
            for key in shorthand_binary_keys:
                nested = payload.get(key)
                if isinstance(nested, (list, tuple)) and len(nested) >= 2:
                    _walk_expr(nested[0])
                    _walk_expr(nested[1])
                elif isinstance(nested, Mapping):
                    _walk_expr(dict(nested).get("left") or dict(nested).get("a"))
                    _walk_expr(dict(nested).get("right") or dict(nested).get("b"))
                else:
                    malformed_node_count += 1
            return
        shorthand_indicators = [
            key for key in payload.keys()
            if _string(key).lower() not in {"left", "right", "value", "binary", "field", "column", "window", "period"}
            and _string(key).lower() not in _SUPPORTED_DSL_COMPARE_OPS
            and _string(key).lower() not in {"all", "any", "not"}
        ]
        known_indicator_keys = [key for key in shorthand_indicators if _string(key).lower() in _SUPPORTED_DSL_INDICATORS]
        if known_indicator_keys:
            for key in known_indicator_keys:
                _walk_expr({"indicator": _string(key).lower(), **(_as_dict(payload.get(key)))})
            return
        if shorthand_indicators:
            for key in shorthand_indicators:
                unsupported_indicators.add(_string(key).lower())
            return
        fallback_node_count += 1

    def _walk_condition(node: Any) -> None:
        nonlocal malformed_node_count, fallback_node_count
        if node in _EMPTY_VALUES:
            return
        if not isinstance(node, Mapping):
            malformed_node_count += 1
            return
        payload = dict(node)
        if "all" in payload:
            for item in _as_list(payload.get("all")):
                _walk_condition(item)
            return
        if "any" in payload:
            for item in _as_list(payload.get("any")):
                _walk_condition(item)
            return
        if "not" in payload:
            _walk_condition(payload.get("not"))
            return
        op = _string(payload.get("op")).lower()
        if op:
            if op not in _SUPPORTED_DSL_COMPARE_OPS:
                unsupported_compare_ops.add(op)
            _walk_expr(payload.get("left"))
            _walk_expr(payload.get("right"))
            return
        shorthand_compare_keys = [
            key for key in payload.keys() if _string(key).lower() in _SUPPORTED_DSL_COMPARE_OPS
        ]
        if shorthand_compare_keys:
            for key in shorthand_compare_keys:
                nested = payload.get(key)
                if isinstance(nested, (list, tuple)) and len(nested) >= 2:
                    _walk_expr(nested[0])
                    _walk_expr(nested[1])
                elif isinstance(nested, Mapping):
                    nested_payload = dict(nested)
                    _walk_expr(nested_payload.get("left") or nested_payload.get("a"))
                    _walk_expr(nested_payload.get("right") or nested_payload.get("b"))
                else:
                    malformed_node_count += 1
            return
        fallback_node_count += 1

    payload = _as_dict(raw_dsl)
    entry = payload.get("entry")
    exit_payload = payload.get("exit")
    if entry in _EMPTY_VALUES:
        fallback_node_count += 1
    else:
        _walk_condition(entry)
    if exit_payload not in _EMPTY_VALUES:
        _walk_condition(exit_payload)

    unsupported_rule_count = (
        len(unsupported_fields)
        + len(unsupported_indicators)
        + len(unsupported_compare_ops)
        + len(unsupported_binary_ops)
        + malformed_node_count
        + fallback_node_count
    )
    return {
        "unsupported_rule_count": int(unsupported_rule_count),
        "unsupported_fields": sorted(unsupported_fields),
        "unsupported_indicators": sorted(unsupported_indicators),
        "unsupported_compare_ops": sorted(unsupported_compare_ops),
        "unsupported_binary_ops": sorted(unsupported_binary_ops),
        "malformed_node_count": int(malformed_node_count),
        "fallback_node_count": int(fallback_node_count),
    }


def _collect_trade_plan_node_refs(value: Any) -> list[str]:
    refs: list[str] = []
    if isinstance(value, Mapping):
        payload = dict(value)
        for key in (
            "trade_plan_node_id",
            "trade_plan_step_id",
            "plan_node_id",
            "mapped_trade_plan_node_id",
            "node_id",
        ):
            token = _string(payload.get(key))
            if token:
                refs.append(token)
        for key in ("trade_plan_node_ids", "claim_ids", "mapped_trade_plan_node_ids"):
            refs.extend(_dedup_strings(_as_list(payload.get(key))))
        for child in payload.values():
            refs.extend(_collect_trade_plan_node_refs(child))
    elif isinstance(value, list):
        for item in value:
            refs.extend(_collect_trade_plan_node_refs(item))
    return _dedup_strings(refs)
