"""Batch factor computation with explicit data access and no tool envelopes."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

from .measurements import (
    _compute_scalar_factor_bundle, _load_valuation_snapshot, _parse_date_value,
    _select_financial_snapshot, _sort_klines_ascending,
)
from .styles import _extract_style_exposures

logger = logging.getLogger(__name__)
_BATCH_FACTORS_SUPPORTED = {"momentum", "value", "quality", "growth", "volatility", "reversal"}


@dataclass(frozen=True)
class BatchFactorRequest:
    codes: tuple[str, ...]
    factors: tuple[str, ...] = ("momentum", "value", "quality", "growth")
    persist: bool = True
    compute_ic: bool = True
    period: int = 20
    max_codes: int = 1000
    ic_horizons: tuple[int, ...] = (5, 10, 20, 60)

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> "BatchFactorRequest":
        codes = values.get("codes", [])
        if not isinstance(codes, list) or not codes:
            raise ValueError("codes (list of stock codes) is required")
        return cls(
            codes=tuple(codes),
            factors=tuple(values.get("factors", ["momentum", "value", "quality", "growth"])),
            persist=bool(values.get("persist", values.get("store", True))),
            compute_ic=bool(values.get("compute_ic", True)),
            period=int(values.get("period", 20) or 20),
            max_codes=int(values.get("max_codes", 1000) or 1000),
            ic_horizons=tuple(int(h) for h in (values.get("ic_horizons") or [5, 10, 20, 60])),
        )


@dataclass
class BatchFactorResult:
    data: dict[str, Any]
    source_chain: list[str]


def _batch_ic_neutralize_enabled() -> bool:
    """P0-2: 每日 batch IC 是否走行业/市值/beta 中性化的 dual-IC 路径。

    默认 OFF：保持历史行为（AnalysisFactorsMixin.calculate_factor_ic，无中性化）。
    ON：改用 FactorAnalyzer.calculate_ic_dual，对齐 factor_vals 的 per-stock 风格暴露做截面残差中性化。
    """
    raw = os.getenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED")
    if raw is None:
        return False
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


async def _load_klines_with_fallback(
    *,
    db: Any,
    code: str,
    limit: int = 252,
) -> tuple[list[dict], list[str]]:
    klines = await db.get_klines(code, limit=limit)
    source_chain = ["db.get_klines"]
    if klines:
        return list(klines), source_chain

    # PR-F4: 因子计算场景下，本地 DB 已有 5 年历史数据，不需要网络 fallback
    # 避免网络超时导致大量股票计算失败
    return [], source_chain


async def _factor_date_from_bars(db: Any) -> Any:
    """The session the factors describe: the most recent date with bars.

    This used to be ``datetime.now().date()``, which is the day the job happened to
    run rather than a trading session. Run on a weekend or a holiday it wrote a
    ``factor_date`` that exists nowhere in ``kline_1d``, so anything joining factors
    to bars on the trading calendar matched nothing — 2026-10-18 is a Sunday and no
    bar will ever carry it.

    Deriving it from the data makes a re-run idempotent: before the next session
    opens the newest bar is still the previous one, so the same rows are upserted
    instead of a new impossible date appearing. Falls back to the wall-clock date
    only when there are no bars at all, which is the one case where there is
    nothing better to say.
    """

    try:
        async with db.acquire() as conn:
            rows = await conn.fetch("SELECT max(substr(time, 1, 10)) AS latest FROM kline_1d")
    except Exception as exc:
        logger.warning("batch_compute_factors could not read the latest bar date: %s", exc)
        return datetime.now().date()

    raw = ""
    if rows:
        first = rows[0]
        raw = str((first.get("latest") if isinstance(first, dict) else first[0]) or "")
    if not raw:
        return datetime.now().date()
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        logger.warning("batch_compute_factors saw an unparsable latest bar date: %r", raw)
        return datetime.now().date()


async def compute_batch_factors(request: BatchFactorRequest, *, db: Any) -> BatchFactorResult:
    codes = request.codes
    if not codes:
        raise ValueError("codes (list of stock codes) is required")
    factors = list(request.factors)
    unknown = [factor for factor in factors if factor not in _BATCH_FACTORS_SUPPORTED]
    if unknown:
        raise ValueError(f"Unsupported factors for batch: {unknown}. Supported: {sorted(_BATCH_FACTORS_SUPPORTED)}")
    persist, compute_ic, period = request.persist, request.compute_ic, request.period
    results = {}
    errors = []
    persist_buffer = []
    # Factors this pass could not measure, by reason. Counted rather than
    # dropped: an unmeasurable factor writes no row, and without this the run
    # would report nothing about what it skipped.
    factor_reasons: dict[str, str] = {}
    unmeasurable_counts: dict[str, int] = {}
    # The date of the bars, not the date of the run. See `_factor_date_from_bars`.
    today = await _factor_date_from_bars(db)

    for stock_code in codes[:int(request.max_codes or 1000)]:
        try:
            factor_reasons.clear()
            klines, _source_chain = await _load_klines_with_fallback(db=db, code=stock_code, limit=252)
            if not klines:
                errors.append({"code": stock_code, "error": "no kline data"})
                continue

            ordered_klines = _sort_klines_ascending(klines)
            closes = [item.get("close") for item in ordered_klines if isinstance(item, dict) and item.get("close") is not None]
            if len(closes) < 20:
                errors.append({"code": stock_code, "error": "insufficient data"})
                continue

            financials = await db.get_financials(stock_code, limit=8)
            latest_fin = _select_financial_snapshot(financials)
            valuation_snapshot = await _load_valuation_snapshot(db, stock_code)
            factor_values = _compute_scalar_factor_bundle(
                closes,
                financial_snapshot=latest_fin,
                valuation_snapshot=valuation_snapshot,
                factors=factors,
                unmeasurable=factor_reasons,
            )
            for reason in factor_reasons.values():
                unmeasurable_counts[reason] = unmeasurable_counts.get(reason, 0) + 1

            results[stock_code] = factor_values
            if persist and factor_values:
                persist_buffer.append(
                    {
                        "stock_code": stock_code,
                        "factor_date": today,
                        "values": factor_values,
                    }
                )
        except Exception as exc:
            errors.append({"code": stock_code, "error": str(exc)})

    if persist and persist_buffer:
        try:
            if hasattr(db, "save_factor_values_batch"):
                await db.save_factor_values_batch(persist_buffer)
            else:
                for item in persist_buffer:
                    await db.save_factor_values(item["stock_code"], item["factor_date"], item["values"])
        except Exception as exc:
            logger.warning("batch_compute_factors persist batch failed, retrying row-wise: %s", exc)
            for item in persist_buffer:
                try:
                    await db.save_factor_values(item["stock_code"], item["factor_date"], item["values"])
                except Exception as row_exc:
                    errors.append({"code": item["stock_code"], "error": f"persist failed: {row_exc}"})

    ic_results = {}
    # IC that could not be measured. Reported rather than dropped: a factor whose
    # cross-section is constant has no IC, and silently persisting 0.0 for it is
    # how "unmeasurable" became "measured zero".
    skipped_ic: list[dict] = []
    if compute_ic and len(results) >= 10:
        # PR-F5: 多周期 IC 计算（5/10/20/60 日）
        # 正确的 IC 计算：用 T-horizon 天的因子值 vs T-horizon 到 T 的实际收益率
        # 避免 look-ahead bias：因子值必须在收益率观测期之前计算
        ic_horizons = [int(h) for h in (request.ic_horizons or [5, 10, 20, 60])]
        neutralize = _batch_ic_neutralize_enabled()
        for horizon in ic_horizons:
            horizon_ic = {}
            for factor_name in factors:
                factor_vals = []
                forward_rets = []
                # P0-2: 与 factor_vals 对齐的 per-stock 风格暴露（仅中性化开启时收集）
                style_industries: list[Any] = []
                style_market_caps: list[Any] = []
                style_betas: list[Any] = []
                for stock_code, factor_values_map in results.items():
                    if factor_name not in factor_values_map:
                        continue
                    try:
                        klines = await db.get_klines(stock_code, limit=horizon + 252)
                        if not klines or len(klines) < horizon + 60:
                            continue
                        ordered_klines = _sort_klines_ascending(klines)
                        closes = [float(item.get("close", 0) or 0) for item in ordered_klines]
                        if len(closes) < horizon + 60:
                            continue

                        # 正确逻辑：
                        # 1. 取 T-horizon 时刻的 K 线数据计算因子值（滞后因子）
                        # 2. forward_return = closes[T] / closes[T-horizon] - 1
                        lagged_idx = len(closes) - horizon - 1  # T-horizon 的位置
                        if lagged_idx < 60:
                            continue
                        lagged_closes = closes[:lagged_idx + 1]
                        if len(lagged_closes) < 30:
                            continue

                        # 用滞后数据重新计算因子值
                        lagged_date = _parse_date_value(ordered_klines[lagged_idx].get("date"))
                        financials = await db.get_financials(stock_code, limit=8)
                        lagged_fin = _select_financial_snapshot(financials, as_of_date=lagged_date)
                        lagged_valuation = await _load_valuation_snapshot(db, stock_code, as_of_date=lagged_date)
                        lagged_reasons: dict[str, str] = {}
                        lagged_bundle = _compute_scalar_factor_bundle(
                            lagged_closes,
                            financial_snapshot=lagged_fin,
                            valuation_snapshot=lagged_valuation,
                            factors=[factor_name],
                            unmeasurable=lagged_reasons,
                        )
                        if factor_name not in lagged_bundle:
                            # Not measurable at the signal date, so it contributes
                            # no observation rather than a zero.
                            for reason in lagged_reasons.values():
                                unmeasurable_counts[reason] = unmeasurable_counts.get(reason, 0) + 1
                            continue
                        lagged_fv = float(lagged_bundle[factor_name])

                        # 基本面因子需要有 financials 数据
                        if factor_name in {"value", "quality", "growth"} and not lagged_fin:
                            continue

                        # forward return = 从 T-horizon 到 T 的实际收益率
                        close_at_signal = closes[lagged_idx]
                        close_at_end = closes[-1]
                        if close_at_signal > 0 and close_at_end > 0:
                            factor_vals.append(lagged_fv)
                            forward_rets.append((close_at_end - close_at_signal) / close_at_signal)
                            # P0-2: 仅在中性化开启时取风格暴露，保持 OFF 路径零额外开销
                            if neutralize:
                                try:
                                    stock_info = await db.get_stock_info(stock_code)
                                except Exception:
                                    stock_info = None
                                styles = _extract_style_exposures(stock_info, lagged_fin)
                                style_industries.append(styles.get("industry"))
                                style_market_caps.append(styles.get("market_cap"))
                                style_betas.append(styles.get("beta"))
                    except Exception as _swallowed:
                        logger.warning("packages/akshare-mcp/src/akshare_mcp/tools/managers/quant_mgr_classic.py:617: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                        continue

                if len(factor_vals) >= 10:
                    if neutralize:
                        # P0-2: 行业/市值/beta 截面残差中性化（dual-IC）。
                        # 风格暴露与 factor_vals 一一对齐；缺失时 calculate_ic_dual 内部自动降级回原始值。
                        from ..factor_analysis import FactorAnalyzer

                        dual = FactorAnalyzer.calculate_ic_dual(
                            factor_vals,
                            forward_rets,
                            industry=style_industries or None,
                            market_cap=style_market_caps or None,
                            beta=style_betas or None,
                            enable_neutralization=True,
                        )
                        ic_val = dual.get("normal_ic")
                        rank_ic = dual.get("rank_ic")
                    else:
                        from aiask_quant_core.factor_calculator.analysis import AnalysisFactorsMixin

                        ic_data = AnalysisFactorsMixin.calculate_factor_ic(factor_vals, forward_rets)
                        ic_val = ic_data.get("ic")
                        rank_ic = ic_data.get("rank_ic")

                    # An undefined correlation is not a zero IC. Writing 0.0 into
                    # factor_ic_history made an unmeasurable factor look like a
                    # measured one, and the row carried the full sample size.
                    if ic_val is None or rank_ic is None:
                        skipped_ic.append(
                            {
                                "factor": factor_name,
                                "horizon": horizon,
                                "reason": "undefined_correlation",
                                "sample_size": len(factor_vals),
                            }
                        )
                        continue

                    ic_val = float(ic_val)
                    rank_ic = float(rank_ic)
                    horizon_ic[factor_name] = {
                        "ic": ic_val,
                        "rank_ic": rank_ic,
                        "sample_size": len(factor_vals),
                    }
                    if persist:
                        await db.save_factor_ic(factor_name, str(horizon), today, ic_val, rank_ic, len(factor_vals))

            if horizon_ic:
                ic_results[f"horizon_{horizon}"] = horizon_ic
        # 兼容旧格式：取 period=20 的结果作为顶层 ic
        if f"horizon_{period}" in ic_results:
            ic_results.update(ic_results[f"horizon_{period}"])

    return BatchFactorResult(
        data={
            "computed_count": len(results),
            "error_count": len(errors),
            "errors": errors[:10],
            "factors": factors,
            "ic": ic_results,
            "ic_skipped_count": len(skipped_ic),
            "ic_skipped": skipped_ic[:10],
            "unmeasurable_counts": unmeasurable_counts,
            "persisted": persist,
            "store": persist,
        },
        source_chain=(
            ["db.get_klines", "db.save_factor_values", "db.save_factor_ic"]
            if persist
            else ["db.get_klines"]
        ),
    )
