"""MCP registration for factor_profile."""
from __future__ import annotations

from ..storage import get_db
from ..utils import ok
from ..utils import fail
from akshare_mcp.services.factors.profile import (
    _FACTOR_REGISTRY,
    _OVERSOLD_SIGNAL_MAP,
    _build_factor_profile,
    _collect_peer_factor_values,
    _factor_error_payload,
    _fetch_peer_codes,
    build_cross_section_summary,
    compute_signal_hit_rate,
    normalize_klines,
)


def register(mcp):
    """注册因子画像工具"""

    @mcp.tool()
    async def get_factor_profile(
        code: str,
        factors: str = "rsi,macd,momentum",
        lookback_days: int = 250,
    ):
        """
        因子画像 — 返回因子当前值 + 时间序列 + 历史分位 + 趋势 + z-score

        为 AI 提供完整的因子运行上下文，辅助投资决策推理。

        Args:
            code: 股票代码（如 000001, 600519）
            factors: 需要画像的因子列表（逗号分隔），可选值:
                rsi / rsi_14, rsi_6, macd, momentum / momentum_20d,
                momentum_5d, momentum_60d
            lookback_days: K 线回溯天数（默认 250，约 1 年交易日）

        Returns:
            dict: 包含每个因子的 current / series_30d / percentile_1y /
                  percentile_3y / trend / rolling_zscore

        Examples:
            get_factor_profile(code="000001")
            get_factor_profile(code="600519", factors="rsi,macd,momentum_60d")
        """
        try:
            db = get_db()
            klines = await db.get_klines(code, limit=max(lookback_days, 250))
            if not klines or len(klines) < 30:
                return fail(f"K 线数据不足（需要至少 30 条，实际 {len(klines) if klines else 0} 条）")

            ordered_klines = normalize_klines(klines)
            closes = [float(k.get("close", 0) or 0) for k in ordered_klines]
            stock_info = None
            try:
                stock_info = await db.get_stock_info(code)
            except Exception:
                stock_info = None
            industry = (stock_info or {}).get("industry", "")
            industry_codes, market_codes = await _fetch_peer_codes(db, code, industry)

            # 解析请求的因子列表
            requested = [f.strip().lower() for f in factors.split(",") if f.strip()]
            if not requested:
                requested = ["rsi", "macd", "momentum"]

            result_factors = {}
            for factor_name in requested:
                compute_fn = _FACTOR_REGISTRY.get(factor_name)
                if compute_fn is None:
                    result_factors[factor_name] = _factor_error_payload(f"不支持的因子: {factor_name}")
                    continue

                try:
                    series = compute_fn(closes)
                    profile = _build_factor_profile(series, len(closes))
                    current = profile.get("current")
                    industry_summary = build_cross_section_summary(
                        current,
                        await _collect_peer_factor_values(db, industry_codes, lookback_days, compute_fn),
                    )
                    market_summary = build_cross_section_summary(
                        current,
                        await _collect_peer_factor_values(db, market_codes, lookback_days, compute_fn),
                    )
                    profile["industry_rank"] = industry_summary.get("rank")
                    profile["industry_total"] = industry_summary.get("total")
                    profile["market_percentile"] = market_summary.get("percentile")
                    oversold_meta = _OVERSOLD_SIGNAL_MAP.get(factor_name)
                    if oversold_meta:
                        hit_rate = compute_signal_hit_rate(
                            ordered_klines,
                            signal=oversold_meta["signal"],
                            forward_days=[5, 10],
                            signal_params=oversold_meta["signal_params"],
                        )
                        profile["historical_oversold_recovery"] = {
                            "sample_count": hit_rate.get("sample_count", 0),
                            "5d": hit_rate.get("forward_returns", {}).get("5d", {}),
                            "10d": hit_rate.get("forward_returns", {}).get("10d", {}),
                        }
                    result_factors[factor_name] = profile
                except Exception as e:
                    result_factors[factor_name] = _factor_error_payload(str(e))

            return ok({
                "code": code,
                "kline_count": len(closes),
                "industry": industry,
                "factors": result_factors,
            })

        except Exception as e:
            return fail(str(e))
