"""Normalize backtest inputs and enforce trading-calendar and market constraints."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

import numpy as np

from .utils import _ensure_dict_list, align_klines_by_trade_date, duplicate_trade_dates


class InvalidHistory(ValueError):
    """A known input rejection with its public response fields."""

    def __init__(self, message: str, **context: Any):
        super().__init__(message)
        self.response = {"success": False, "error": message, **context}


def single_history(code: str, klines: list[Any]) -> list[dict[str, Any]]:
    if not klines:
        raise InvalidHistory("No kline data")
    rows = _ensure_dict_list(klines)
    duplicates = duplicate_trade_dates(rows)
    if duplicates:
        raise InvalidHistory("duplicate_trade_dates", code=code, duplicate_dates=duplicates)
    return rows


def portfolio_history(market_data: dict[str, list[Any]]) -> tuple[list[str], dict[str, list[dict[str, Any]]]]:
    if not market_data:
        raise InvalidHistory("No portfolio market data")
    normalized_data = {}
    for raw_code, raw_klines in dict(market_data or {}).items():
        code = str(raw_code or "").strip()
        if not code or not raw_klines:
            continue
        rows = _ensure_dict_list(raw_klines)
        if rows:
            normalized_data[code] = rows
    if len(normalized_data) <= 1:
        raise InvalidHistory("Portfolio backtest requires at least two instruments")

    try:
        common_dates, aligned = align_klines_by_trade_date(normalized_data)
    except ValueError as exc:
        raise InvalidHistory(str(exc)) from exc
    if len(aligned) <= 1:
        raise InvalidHistory("Insufficient dated kline data for portfolio backtest")
    if len(common_dates) < 3:
        raise InvalidHistory("Insufficient shared trading dates for portfolio backtest")
    return common_dates, aligned


_A_SHARE_MARKET_RULESETS = {"cn_equity", "a_share", "ashare", "cn_stock", "china_equity"}


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return float(default)
    return float(result) if np.isfinite(result) else float(default)


def _resolve_market_ruleset(args: Dict[str, Any]) -> str:
    return str(args.get("market_ruleset") or "").strip().lower()


def _is_a_share_ruleset(args: Dict[str, Any]) -> bool:
    return _resolve_market_ruleset(args) in _A_SHARE_MARKET_RULESETS


@dataclass(frozen=True)
class TradingRules:
    lot_size: int
    sell_tax_rate: float
    t_plus_one: bool

    @classmethod
    def from_params(cls, args: dict[str, Any], *, portfolio: bool = False) -> TradingRules:
        # Only shared-cash execution defaults to A-share rules. Its public
        # cost audit, like single-name execution, uses the explicit ruleset.
        a_share_rules = (portfolio and not args.get("market_ruleset")) or _is_a_share_ruleset(args)
        lot = 100 if a_share_rules else 1
        return cls(
            lot_size=max(1, int(args.get("min_trade_lot", lot) or lot)),
            sell_tax_rate=_safe_float(args.get("sell_tax_rate"), 0.001 if a_share_rules else 0.0),
            t_plus_one=bool(args.get("t_plus_one", a_share_rules)),
        )


def _get_limit_ratio(code: str) -> float:
    """根据股票代码判断涨跌停幅度。"""
    c = str(code).strip()
    for prefix in ("sh", "sz", "bj", "SH", "SZ", "BJ"):
        if c.startswith(prefix):
            c = c[len(prefix) :]
            break
    if c.startswith("300") or c.startswith("301") or c.startswith("688"):
        return 0.20
    return 0.10


def _build_tradability_mask(
    closes: np.ndarray,
    volumes: Optional[np.ndarray] = None,
    code: str = "",
    is_st: bool = False,
) -> np.ndarray:
    """构建可交易性掩码（停牌 + 涨跌停保守过滤）。"""
    n = len(closes)
    mask = np.ones(n, dtype=bool)

    if volumes is not None and len(volumes) == n:
        mask &= volumes > 0

    limit_ratio = 0.05 if is_st else _get_limit_ratio(code)
    tolerance = 0.002
    for i in range(1, n):
        prev = closes[i - 1]
        if prev <= 0:
            continue
        change = (closes[i] - prev) / prev
        if change >= limit_ratio - tolerance or change <= -(limit_ratio - tolerance):
            mask[i] = False
    return mask
