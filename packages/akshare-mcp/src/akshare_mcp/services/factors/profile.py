"""因子画像工具。"""

from typing import Any

import numpy as np
from scipy import stats as sp_stats

from akshare_mcp.services.data_pipeline import build_cross_section_summary, compute_signal_hit_rate, normalize_klines
from akshare_mcp.storage import get_db
from akshare_mcp.services.factor_calculator import factor_calculator
from akshare_mcp.utils import ok, fail
import logging

logger = logging.getLogger(__name__)


# ── 因子名 → 计算逻辑映射 ──

def _compute_rsi_14(closes):
    return factor_calculator.calculate_rsi(closes, period=14, as_series=True)

def _compute_rsi_6(closes):
    return factor_calculator.calculate_rsi(closes, period=6, as_series=True)

def _compute_macd(closes):
    return factor_calculator.calculate_macd(closes, as_series=True)

def _compute_momentum_5d(closes):
    return factor_calculator.calculate_momentum(closes, period=5, as_series=True)

def _compute_momentum_20d(closes):
    return factor_calculator.calculate_momentum(closes, period=20, as_series=True)

def _compute_momentum_60d(closes):
    return factor_calculator.calculate_momentum(closes, period=60, as_series=True)


_FACTOR_REGISTRY = {
    "rsi": _compute_rsi_14,
    "rsi_14": _compute_rsi_14,
    "rsi_6": _compute_rsi_6,
    "macd": _compute_macd,
    "momentum": _compute_momentum_20d,
    "momentum_5d": _compute_momentum_5d,
    "momentum_20d": _compute_momentum_20d,
    "momentum_60d": _compute_momentum_60d,
}

_OVERSOLD_SIGNAL_MAP = {
    "rsi": {"signal": "rsi_oversold", "signal_params": {"period": 14, "threshold": 30}},
    "rsi_14": {"signal": "rsi_oversold", "signal_params": {"period": 14, "threshold": 30}},
    "rsi_6": {"signal": "rsi_oversold", "signal_params": {"period": 6, "threshold": 20}},
}


# ── 辅助计算 ──

def _percentile_of(series: np.ndarray, current: float, lookback: int) -> float | None:
    """计算 current 在 series[-lookback:] 中的百分位"""
    valid = series[-lookback:] if len(series) >= lookback else series
    valid = valid[~np.isnan(valid)]
    if len(valid) < 10:
        return None
    return round(float(sp_stats.percentileofscore(valid, current, kind="rank")), 1)


def _compute_trend(series: np.ndarray, window: int = 10) -> str:
    """用线性回归斜率判断趋势方向"""
    tail = series[-window:]
    tail = tail[~np.isnan(tail)]
    if len(tail) < 5:
        return "unknown"
    x = np.arange(len(tail), dtype=np.float64)
    slope, _, _, _, _ = sp_stats.linregress(x, tail)
    # 阈值：斜率的绝对值相对于序列标准差
    std = float(np.std(tail))
    if std < 1e-12:
        return "stable"
    normalized_slope = slope / std
    if normalized_slope > 0.15:
        return "strengthening"
    elif normalized_slope < -0.15:
        return "weakening"
    return "stable"


def _rolling_zscore(series: np.ndarray, window: int = 60) -> float | None:
    """计算滚动 z-score：(current - mean_window) / std_window"""
    valid = series[~np.isnan(series)]
    if len(valid) < 10:
        return None
    recent = valid[-window:] if len(valid) >= window else valid
    mean = float(np.mean(recent))
    std = float(np.std(recent))
    if std < 1e-12:
        return 0.0
    current = float(valid[-1])
    return round((current - mean) / std, 4)


def _build_factor_profile(series: np.ndarray, total_len: int) -> dict:
    """从因子序列构建画像 dict"""
    valid = series[~np.isnan(series)]
    if len(valid) == 0:
        return {
            "current": None,
            "series_30d": None,
            "percentile_1y": None,
            "percentile_3y": None,
            "trend": "unknown",
            "rolling_zscore": None,
            "industry_rank": None,
            "industry_total": None,
            "market_percentile": None,
            "historical_oversold_recovery": None,
        }

    current = round(float(valid[-1]), 4)
    # 近 30 日序列
    series_30d = valid[-30:].tolist() if len(valid) >= 1 else []
    series_30d = [round(v, 4) for v in series_30d]

    return {
        "current": current,
        "series_30d": series_30d,
        "percentile_1y": _percentile_of(series, current, lookback=250),
        "percentile_3y": _percentile_of(series, current, lookback=750),
        "trend": _compute_trend(series),
        "rolling_zscore": _rolling_zscore(series),
        "industry_rank": None,
        "industry_total": None,
        "market_percentile": None,
        "historical_oversold_recovery": None,
    }


def _series_last_value(series: np.ndarray) -> float | None:
    valid = series[~np.isnan(series)] if isinstance(series, np.ndarray) else np.array([], dtype=np.float64)
    if len(valid) == 0:
        return None
    return float(valid[-1])


def _factor_error_payload(message: str) -> dict:
    return {
        "current": None,
        "series_30d": None,
        "percentile_1y": None,
        "percentile_3y": None,
        "trend": "unknown",
        "rolling_zscore": None,
        "industry_rank": None,
        "industry_total": None,
        "market_percentile": None,
        "historical_oversold_recovery": None,
        "error": message,
    }


async def _fetch_peer_codes(db, code: str, industry: str) -> tuple[list[str], list[str]]:
    if not hasattr(db, "acquire"):
        return [], []
    try:
        async with db.acquire() as conn:
            # P3-B4 fix: stocks 表实际列名为 stock_code 而非 code(对话式复测发现)
            # 历史问题:silent OperationalError 导致 industry_total=1(应为 ~37 酿酒行业)
            # 修复:column rename + SELECT alias 让上层 row["code"] 仍然兼容
            market_rows = await conn.fetch(
                """SELECT stock_code AS code FROM stocks
                   WHERE stock_code <> $1
                   ORDER BY market_cap DESC NULLS LAST LIMIT 80""",
                code,
            )
            industry_rows = []
            if industry:
                industry_rows = await conn.fetch(
                    """SELECT stock_code AS code FROM stocks
                       WHERE industry = $1 AND stock_code <> $2
                       ORDER BY market_cap DESC NULLS LAST LIMIT 40""",
                    industry,
                    code,
                )
        industry_codes_db = [row["code"] for row in industry_rows]
        market_codes_db = [row["code"] for row in market_rows]

        # P3-5.12 fix: industry_total 取自 search.search_stocks(诊断报告 §5.12)
        # P3-B4 fix: 列名修复 + search_stocks 是 register_*() 闭包内的 @mcp.tool,
        #            module 级 import 拿不到。这里直接查 db 即可,无需走 MCP 工具调用
        # 历史问题:db.stocks.industry 字段填充不全(尤其新股),导致 industry_total 偏小
        # 修复:db 拿不到时降级到直接 SQL count 同行业作为 industry_total 上限参考
        if industry and len(industry_codes_db) < 5:
            try:
                async with db.acquire() as conn2:
                    # 不限制 LIMIT,只查代码不查全字段(避免大查询)
                    extra_rows = await conn2.fetch(
                        """SELECT stock_code AS code FROM stocks
                           WHERE industry LIKE $1 AND stock_code <> $2
                           ORDER BY market_cap DESC NULLS LAST LIMIT 50""",
                        f"%{industry}%",
                        code,
                    )
                extra_codes = [row["code"] for row in extra_rows if row["code"] not in industry_codes_db]
                if extra_codes:
                    industry_codes_db = (industry_codes_db + extra_codes)[:50]
            except Exception as _swallowed:
                logger.warning("packages/akshare-mcp/src/akshare_mcp/services/factors/profile.py:203: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                pass

        return industry_codes_db, market_codes_db
    except Exception:
        return [], []


async def _collect_peer_factor_values(db, codes: list[str], lookback_days: int, compute_fn) -> list[float]:
    values = []
    for peer_code in codes:
        try:
            peer_klines = await db.get_klines(peer_code, limit=max(lookback_days, 250))
            ordered = normalize_klines(peer_klines)
            closes = [float(item.get("close", 0) or 0) for item in ordered if item.get("close") is not None]
            if len(closes) < 30:
                continue
            current = _series_last_value(compute_fn(closes))
            if current is not None and np.isfinite(current):
                values.append(float(current))
        except Exception as _swallowed:
            logger.warning("packages/akshare-mcp/src/akshare_mcp/services/factors/profile.py:223: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            continue
    return values


# ── MCP 工具注册 ──
