"""Pure formatting helpers for bounded backtest reports.

This module deliberately has no engine, storage, or runtime imports.  The
backtest application can use it while preserving the historical exports from
``backtest_filter``.
"""

from __future__ import annotations

from copy import deepcopy
import logging
from typing import Any

logger = logging.getLogger(__name__)


def summarize_numeric_series(values: Any) -> dict[str, Any]:
    if not isinstance(values, (list, tuple)):
        return {}
    numeric: list[float] = []
    for item in values:
        try:
            numeric.append(float(item))
        except (TypeError, ValueError) as exc:
            logger.warning("backtest report ignored non-numeric curve item %r: %s", item, exc)
    if not numeric:
        return {"points": len(values)} if values else {}
    return {
        "points": len(values),
        "first": round(numeric[0], 6),
        "last": round(numeric[-1], 6),
        "min": round(min(numeric), 6),
        "max": round(max(numeric), 6),
    }


def compact_small_mapping(value: Any, *, limit: int = 24) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    compact: dict[str, Any] = {}
    for key, item in list(value.items())[:limit]:
        if item in (None, "", [], {}):
            continue
        if isinstance(item, (str, int, float, bool)):
            compact[str(key)] = item
            continue
        if isinstance(item, dict):
            nested = {
                str(nested_key): nested_value
                for nested_key, nested_value in list(item.items())[:8]
                if isinstance(nested_value, (str, int, float, bool)) or nested_value is None
            }
            if nested:
                compact[str(key)] = nested
            else:
                compact[f"{key}_summary"] = {
                    "node_type": "dict",
                    "key_count": len(item),
                    "keys": [str(nested_key) for nested_key in list(item.keys())[:12]],
                }
            continue
        if isinstance(item, list):
            if item and all(isinstance(entry, (str, int, float, bool)) or entry is None for entry in item[:16]):
                compact[str(key)] = list(item[:16])
            compact[f"{key}_count"] = len(item)
    if len(value) > limit:
        compact["truncated_key_count"] = len(value) - limit
    return compact


def compact_backtest_metric_payload(metric: dict[str, Any] | None) -> dict[str, Any]:
    payload = dict(metric or {})
    compact: dict[str, Any] = {}
    omitted = {
        "equity_curve", "cash_curve", "gross_exposure_curve", "net_exposure_curve",
        "trades", "fills", "round_trip_positions", "component_metrics", "metrics",
        "event_window_metrics", "raw_events", "samples", "positions", "orders",
    }
    for key, value in payload.items():
        if key in omitted:
            continue
        if key == "target_layer_oos_return" and value is None:
            compact[key] = None
            continue
        if key == "backtest_assumptions" and isinstance(value, dict):
            compact[key] = deepcopy(value)
            continue
        if value in (None, "", [], {}):
            continue
        if isinstance(value, dict):
            nested = compact_small_mapping(value)
            if nested:
                compact[key] = nested
            continue
        if isinstance(value, list):
            if value and all(isinstance(item, (str, int, float, bool)) or item is None for item in value):
                compact[key] = list(value)[:16]
            compact[f"{key}_count"] = len(value)
            continue
        compact[key] = value
    for curve_key in ("equity_curve", "cash_curve", "gross_exposure_curve", "net_exposure_curve"):
        summary = summarize_numeric_series(payload.get(curve_key))
        if summary:
            compact[f"{curve_key}_summary"] = summary
    return compact
