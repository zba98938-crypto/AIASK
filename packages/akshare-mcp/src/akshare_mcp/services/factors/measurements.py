"""Scalar factor measurements and point-in-time data selection."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime
from typing import Any, Optional

import numpy as np

from aiask_quant_core.storage.sqlite.financial_report_versions import shanghai_close

logger = logging.getLogger(__name__)

def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        parsed = float(value)
        if not math.isfinite(parsed):
            return default
        return parsed
    except (TypeError, ValueError):
        return default


def _parse_date_value(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value or "").strip()
    if not text:
        return None
    for parser in (
        lambda item: date.fromisoformat(item[:10]),
        lambda item: datetime.fromisoformat(item.replace("Z", "+00:00")).date(),
    ):
        try:
            return parser(text)
        except Exception as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/tools/managers/quant_mgr_helpers.py:104: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            continue
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        try:
            return date.fromisoformat(f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}")
        except Exception as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/tools/managers/quant_mgr_helpers.py:110: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None
    return None


def _sort_klines_ascending(klines: list[dict]) -> list[dict]:
    rows = [dict(item) for item in list(klines or []) if isinstance(item, dict)]
    return sorted(
        rows,
        key=lambda item: (
            _parse_date_value(item.get("date")) or date.min,
            str(item.get("date") or ""),
        ),
    )


def _select_financial_snapshot(financials: Any, *, as_of_date: Optional[date] = None) -> dict[str, Any]:
    rows = []
    if isinstance(financials, dict):
        rows = [dict(financials)]
    elif isinstance(financials, list):
        rows = [dict(item) for item in financials if isinstance(item, dict)]
    if not rows:
        return {}

    if as_of_date is None:
        return rows[0]

    dated_rows = []
    for row in rows:
        report_date = _parse_date_value(row.get("report_date"))
        if report_date is None:
            continue
        dated_rows.append((report_date, row))
    dated_rows.sort(key=lambda item: item[0], reverse=True)
    for report_date, row in dated_rows:
        if report_date <= as_of_date:
            return row
    return {}


async def _load_financial_snapshot(db, code: str, *, as_of_date: date) -> dict[str, Any]:
    reader = getattr(db, "get_financial_as_of", None)
    if reader is None:
        return {}
    return await reader(code, as_of_date) or {}


async def _load_valuation_snapshot(
    db,
    code: str,
    *,
    as_of_date: Optional[date] = None,
) -> dict[str, Any]:
    normalized_code = str(code or "").strip()
    if not normalized_code:
        return {}

    if as_of_date is not None:
        if not hasattr(db, "acquire"):
            return {}
        try:
            async with db.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    WITH candidates AS (
                        SELECT time, pe, pb, mkt_cap, price, updated_at,
                               CASE WHEN length(time) = 10 THEN julianday($3)
                                    WHEN substr(time, -1) = 'Z' OR substr(time, -6, 1) IN ('+', '-')
                                         THEN julianday(time)
                                    ELSE julianday(time, '-8 hours') END AS quoted_at
                        FROM stock_quotes
                        WHERE code = $1 AND time >= $2 AND time < date($2, '+1 day')
                    )
                    SELECT pe, pb, mkt_cap, price
                    FROM candidates
                    WHERE quoted_at <= julianday($3) AND julianday(updated_at) <= julianday($3)
                      AND (pe > 0 OR pb > 0 OR mkt_cap > 0)
                    ORDER BY quoted_at DESC, julianday(updated_at) DESC, time DESC
                    LIMIT 1
                    """,
                    normalized_code,
                    as_of_date.isoformat(),
                    shanghai_close(as_of_date).isoformat(),
                )
            if row:
                payload = dict(row)
                return {
                    "pe_ratio": _safe_float(payload.get("pe"), default=0.0),
                    "pb_ratio": _safe_float(payload.get("pb"), default=0.0),
                    "market_cap": _safe_float(payload.get("mkt_cap"), default=0.0),
                    "price": _safe_float(payload.get("price"), default=0.0),
                    "as_of_date": as_of_date,
                }
        except Exception as exc:
            logger.warning("historical valuation snapshot could not be read: %s", type(exc).__name__)
        return {}

    # Fallback: 从 stocks 表取静态 PE/PB（适用于因子计算场景）
    if hasattr(db, "acquire"):
        try:
            async with db.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT pe_ratio, pb_ratio, market_cap FROM stocks WHERE stock_code = $1",
                    normalized_code,
                )
            if row:
                payload = dict(row)
                pe = _safe_float(payload.get("pe_ratio"), default=0.0)
                pb = _safe_float(payload.get("pb_ratio"), default=0.0)
                if pe > 0 or pb > 0:
                    return {
                        "pe_ratio": pe,
                        "pb_ratio": pb,
                        "market_cap": _safe_float(payload.get("market_cap"), default=0.0),
                        "source": "stocks_table",
                    }
        except Exception as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/tools/managers/quant_mgr_helpers.py:206: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            pass

    if hasattr(db, "get_stock_info"):
        try:
            payload = await db.get_stock_info(normalized_code)
            if isinstance(payload, dict):
                return {
                    "pe_ratio": _safe_float(payload.get("pe_ratio"), default=0.0),
                    "pb_ratio": _safe_float(payload.get("pb_ratio"), default=0.0),
                    "market_cap": _safe_float(payload.get("market_cap"), default=0.0),
                    "price": _safe_float(payload.get("price"), default=0.0),
                    "as_of_date": as_of_date,
                }
        except Exception:
            return {}
    return {}


def _finite_or_none(value: Any) -> Optional[float]:
    """Return a finite float, or ``None`` when the value is absent or unusable.

    ``_safe_float`` collapses both cases into a default, and that is what made a
    missing input indistinguishable from a measured zero in the factor bundle.
    """

    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _compute_scalar_factor_bundle(
    closes: list[float],
    *,
    financial_snapshot: Optional[dict[str, Any]] = None,
    valuation_snapshot: Optional[dict[str, Any]] = None,
    factors: Optional[list[str]] = None,
    unmeasurable: Optional[dict[str, str]] = None,
) -> dict[str, float]:
    """Compute scalar factors, omitting every one that cannot be measured.

    The previous version wrote 0.0 for each missing input, which made three
    different facts identical: "the factor is genuinely zero", "the input it
    needs is absent", and "there is too little history to compute it". Momentum
    was the worst case — between 20 and 59 bars it averaged a real m20 with a
    fabricated m60, halving the signal, and below 20 bars it returned exactly
    0.0, ranking a stock with no history as if it had been perfectly flat.

    A factor now appears in the result only when it was measured. Callers that
    pass ``unmeasurable`` receive the reason for each omission, so "not
    measured" can be reported rather than silently read as zero.
    """

    normalized_closes = [float(item) for item in list(closes or []) if item is not None]
    requested = set(factors or [])
    financial_snapshot = dict(financial_snapshot or {})
    valuation_snapshot = dict(valuation_snapshot or {})
    factor_values: dict[str, float] = {}
    reasons: dict[str, str] = {} if unmeasurable is None else unmeasurable

    if "momentum" in requested:
        # Both windows are required. Averaging a real m20 with a fabricated or
        # absent m60 would make this factor mean different things for different
        # stocks inside one cross-sectional ranking.
        if len(normalized_closes) < 60 or not normalized_closes[-20] or not normalized_closes[-60]:
            reasons["momentum"] = "insufficient_history"
        else:
            m20 = (normalized_closes[-1] - normalized_closes[-20]) / normalized_closes[-20]
            m60 = (normalized_closes[-1] - normalized_closes[-60]) / normalized_closes[-60]
            factor_values["momentum"] = float((m20 + m60) / 2.0)

    if "value" in requested:
        pe = _finite_or_none(valuation_snapshot.get("pe_ratio", financial_snapshot.get("pe_ratio")))
        pb = _finite_or_none(valuation_snapshot.get("pb_ratio", financial_snapshot.get("pb_ratio")))
        components = []
        if pe is not None and pe > 0:
            components.append(1.0 / pe)
        if pb is not None and pb > 0:
            components.append(1.0 / pb)
        if components:
            factor_values["value"] = float(sum(components) / len(components))
        else:
            # No positive multiple at all. That covers a loss-making company whose
            # book value is also negative, and a company with no valuation row;
            # both are "not measured" here, not "measured as extremely cheap".
            reasons["value"] = "no_positive_valuation_multiple"

    if "quality" in requested:
        roe = _finite_or_none(financial_snapshot.get("roe"))
        roa = _finite_or_none(financial_snapshot.get("roa"))
        gross_margin = _finite_or_none(financial_snapshot.get("gross_margin"))
        debt_ratio = _finite_or_none(financial_snapshot.get("debt_ratio"))
        parts: list[float] = []
        if roe is not None:
            parts.append((roe / 30.0 if roe > 0 else 0.0) * 0.4)
        if roa is not None:
            parts.append((roa / 15.0 if roa > 0 else 0.0) * 0.3)
        if gross_margin is not None:
            parts.append((gross_margin / 50.0 if gross_margin > 0 else 0.0) * 0.2)
        if debt_ratio is not None:
            parts.append(((1.0 - debt_ratio) if 0 <= debt_ratio < 1 else 0.0) * 0.1)
        if parts:
            factor_values["quality"] = float(sum(parts))
        else:
            reasons["quality"] = "no_financial_snapshot"

    if "growth" in requested:
        components = [
            value
            for value in (
                _finite_or_none(financial_snapshot.get("revenue_growth")),
                _finite_or_none(financial_snapshot.get("profit_growth")),
            )
            if value is not None
        ]
        if components:
            # With both present this is (revenue + profit) / 200, unchanged; with
            # one present it is that one / 100 rather than halving it against a
            # zero that was never reported.
            factor_values["growth"] = float(
                max(min(sum(components) / (100.0 * len(components)), 1.0), -1.0)
            )
        else:
            reasons["growth"] = "no_growth_fields"

    if "volatility" in requested:
        prices = np.array(normalized_closes, dtype=float)
        returns = np.diff(prices) / prices[:-1] if len(prices) > 1 else np.array([], dtype=float)
        annual_vol = float(np.std(returns) * np.sqrt(252)) if len(returns) > 1 else 0.0
        if annual_vol > 0:
            factor_values["volatility"] = float(1.0 / annual_vol)
        else:
            # A flat or one-bar series has no volatility to invert. Writing 0.0
            # here ranked it as the most volatile name in the cross-section.
            reasons["volatility"] = "no_return_variation"

    if "reversal" in requested:
        if len(normalized_closes) >= 6 and normalized_closes[-6]:
            factor_values["reversal"] = float(
                -((normalized_closes[-1] - normalized_closes[-6]) / normalized_closes[-6])
            )
        else:
            reasons["reversal"] = "insufficient_history"

    return factor_values
