"""候选字段、冲突策略和时间规范化。"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timezone
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)


_EMPTY_VALUES = (None, "", [], {})
_SUPPORTED_DSL_FIELDS = {"open", "high", "low", "close", "volume"}
_SUPPORTED_DSL_INDICATORS = {
    "sma",
    "ema",
    "roc",
    "rsi",
    "stddev",
    "zscore",
    "highest",
    "lowest",
    "volume_ratio",
    "atr",
    "adx",
    "turnover_rate",
    "upper_shadow_ratio",
    "rolling_count",
    "slope",
}
_SUPPORTED_DSL_COMPARE_OPS = {
    "gt",
    "gte",
    "lt",
    "lte",
    "eq",
    "ne",
    "cross_above",
    "cross_below",
}
_SUPPORTED_DSL_BINARY_OPS = {"add", "sub", "mul", "div", "max", "min"}
_CONFIDENCE_CONTRACT_VERSION = "p2-stable/v1"
# 模板主导度阈值：default/backfill 兜底证据链里,只要存在任何模板兜底成分
# (template_dominance_score > 0),该 evidence 即标 proxy_only=True / source_type=template_fallback。
# 历史 bug:旧阈值 >=0.999 把 score∈[0,0.999) 的候选(含 score=0 的纯模板兜底、无真实 pack 者)
# 错标成 proxy_only=False/price_volume_confirmation,伪装真实价量证据。与 policy_contract.py
# 的 template_fallback_used(>0) 及 market_evidence.py 的 template_fallback_used(>0) 口径对齐。
_TEMPLATE_FALLBACK_DOMINANCE_THRESHOLD = 0.0
_TREND_EXECUTABLE_DSL_TYPES = {"ma_cross", "momentum", "volatility_breakout", "event_structure_breakout"}
_AMBIGUOUS_REGIME_TOKENS = {
    "明显震荡",
    "震荡",
    "高波动",
    "低波动",
    "趋势良好",
    "趋势较强",
    "市场不好",
    "市场较差",
    "风险较高",
    "风险较低",
    "high noise",
    "range bound",
    "chop",
    "noisy",
    "volatile",
}


def _string(value: Any) -> str:
    return str(value or "").strip()


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return int(default)


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    return []


def _first_non_empty(*values: Any) -> Any:
    for value in values:
        if value not in _EMPTY_VALUES:
            return value
    return None


def _dedup_strings(values: list[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for value in values:
        token = _string(value)
        if not token or token in seen:
            continue
        seen.add(token)
        ordered.append(token)
    return ordered


def _string_list(value: Any) -> list[str]:
    return [token for token in (_string(item) for item in _as_list(value)) if token]


def _normalized_source_type(value: Any) -> Optional[str]:
    token = _string(value).lower()
    return token or None


def _normalize_conflict_resolution_rule(value: Any) -> Optional[Any]:
    if isinstance(value, Mapping):
        payload = {
            key: item
            for key, item in dict(value).items()
            if item not in _EMPTY_VALUES
        }
        return payload or None
    token = _string(value)
    return token or None


def _candidate_value(candidate: Optional[Mapping[str, Any]], key: str) -> Any:
    payload = dict(candidate or {})
    params = _as_dict(payload.get("params"))
    if key in payload and payload.get(key) not in _EMPTY_VALUES:
        return payload.get(key)
    if key in params and params.get(key) not in _EMPTY_VALUES:
        return params.get(key)
    return None


def _normalized_strategy_type(candidate: Optional[Mapping[str, Any]]) -> Optional[str]:
    token = _string(_candidate_value(candidate, "strategy_type") or dict(candidate or {}).get("strategy_type")).lower()
    return token or None


def _coerce_iso_ts(value: Any) -> Optional[str]:
    if value in _EMPTY_VALUES:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time.min)
    else:
        text = _string(value)
        if not text:
            return None
        for parser in (
            lambda item: datetime.fromisoformat(item.replace("Z", "+00:00")),
            lambda item: datetime.combine(date.fromisoformat(item[:10]), time.min),
        ):
            try:
                dt = parser(text)
                break
            except Exception:
                dt = None
        if dt is None:
            digits = "".join(ch for ch in text if ch.isdigit())
            if len(digits) >= 8:
                try:
                    dt = datetime(
                        int(digits[:4]),
                        int(digits[4:6]),
                        int(digits[6:8]),
                        tzinfo=timezone.utc,
                    )
                except Exception as _swallowed:
                    logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                    return None
            else:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _coerce_signal_ts(value: Any) -> Optional[str]:
    return _coerce_iso_ts(value)
