"""Measured style exposures for factor IC neutralization."""
from typing import Any, Dict, Optional
from .measurements import _safe_float

def _extract_style_exposures(
    stock_info: Optional[Dict[str, Any]],
    financial: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """从 stock_info/financial 中提取行业、市值、beta 风格暴露（有则用，无则降级）。"""
    info = stock_info or {}
    fin = financial or {}

    industry = info.get("industry") or fin.get("industry")

    market_cap = None
    for key in (
        "market_cap",
        "total_market_cap",
        "total_mv",
        "circ_mv",
        "float_market_cap",
        "mkt_cap",
    ):
        market_cap = _safe_float(info.get(key), 0.0)
        if market_cap > 0:
            break
        market_cap = _safe_float(fin.get(key), 0.0)
        if market_cap > 0:
            break
    if market_cap is not None and market_cap <= 0:
        market_cap = None

    beta = None
    for key in ("beta", "beta_1y", "beta_250d", "beta_60d"):
        candidate = info.get(key, fin.get(key))
        if candidate is not None:
            beta = _safe_float(candidate, 0.0)
            break

    return {
        "industry": industry,
        "market_cap": market_cap,
        "beta": beta,
    }

