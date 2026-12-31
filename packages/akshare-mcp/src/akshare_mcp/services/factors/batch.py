"""Batch factor computation with explicit data access and no tool envelopes."""
from __future__ import annotations

import logging
import math
import os
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Mapping

from strategy_factory.api.trading_calendar import previous_verified_sessions

from .measurements import (
    _compute_scalar_factor_bundle, _load_financial_snapshot, _load_valuation_snapshot,
    _parse_date_value,
)
from .styles import _extract_style_exposures

logger = logging.getLogger(__name__)
_BATCH_FACTORS_SUPPORTED = {"momentum", "value", "quality", "growth", "volatility", "reversal"}
DEFAULT_IC_HORIZONS = (5, 10, 20, 60)


@dataclass(frozen=True)
class BatchFactorRequest:
    codes: tuple[str, ...]
    factors: tuple[str, ...] = ("momentum", "value", "quality", "growth")
    persist: bool = True
    compute_ic: bool = True
    period: int = 20
    max_codes: int = 1000
    ic_horizons: tuple[int, ...] = DEFAULT_IC_HORIZONS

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
            ic_horizons=tuple(int(h) for h in (values.get("ic_horizons") or DEFAULT_IC_HORIZONS)),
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


async def _factor_date_from_bars(db: Any) -> date:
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


def _closes_by_date(klines: list[dict], end: date) -> dict[date, float]:
    closes = {}
    seen = set()
    for row in klines:
        day = _parse_date_value(row.get("date"))
        if day is None or day > end:
            continue
        if day in seen:
            raise ValueError(f"duplicate_trade_date:{day.isoformat()}")
        seen.add(day)
        try:
            close = float(row.get("close"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(close) and close > 0:
            closes[day] = close
    return dict(sorted(closes.items()))


async def _measure_at_close(db, code, closes, day, factors, *, load_styles=False):
    needs_financials = load_styles or bool({"quality", "growth"}.intersection(factors))
    financials = await _load_financial_snapshot(db, code, as_of_date=day) if needs_financials else {}
    needs_valuation = load_styles or "value" in factors
    valuation = await _load_valuation_snapshot(db, code, as_of_date=day) if needs_valuation else {}
    reasons = {}
    bundle = _compute_scalar_factor_bundle(
        closes, financial_snapshot=financials, valuation_snapshot=valuation,
        factors=factors, unmeasurable=reasons,
    )
    styles = _extract_style_exposures(valuation, financials) if load_styles else {}
    return bundle, reasons, styles


def _style_values(styles, key):
    values = [style.get(key) for style in styles]
    return values if any(value is not None for value in values) else None


class BatchICRun:
    """Collect paired observations across write batches for one market close."""

    def __init__(self, evaluation_date: date, horizons: tuple[int, ...], factors: list[str]):
        self.evaluation_date = evaluation_date
        self.horizons = horizons
        self.factors = factors
        self.neutralize = _batch_ic_neutralize_enabled()
        sessions = previous_verified_sessions(evaluation_date, max(horizons))
        self.signal_dates = {h: sessions[h - 1] for h in horizons if h <= len(sessions)}
        self.samples: dict[int, dict[str, list[tuple[float, float, dict]]]] = {
            h: {factor: [] for factor in factors} for h in horizons
        }
        self.reasons = {h: Counter() for h in self.signal_dates}

    @classmethod
    async def for_scheduler(cls, db: Any, factors: list[str]) -> "BatchICRun":
        return cls(await _factor_date_from_bars(db), DEFAULT_IC_HORIZONS, list(dict.fromkeys(factors)))

    async def add(self, db: Any, stock_code: str, closes: dict[date, float]) -> None:
        for horizon, signal_date in self.signal_dates.items():
            counts = self.reasons[horizon]
            if signal_date not in closes or self.evaluation_date not in closes:
                counts["missing_window_endpoint"] += 1
                continue
            try:
                prefix = [price for day, price in closes.items() if day <= signal_date][-252:]
                bundle, reasons, styles = await _measure_at_close(
                    db, stock_code, prefix, signal_date, self.factors, load_styles=self.neutralize,
                )
                counts.update(reasons.values())
                ret = closes[self.evaluation_date] / closes[signal_date] - 1
                for factor, value in bundle.items():
                    if math.isfinite(value) and math.isfinite(ret):
                        self.samples[horizon][factor].append((value, ret, styles))
                    else:
                        counts["nonfinite_ic_input"] += 1
            except Exception as exc:
                counts["unreadable_ic_input"] += 1
                logger.warning("batch IC inputs could not be read: %s", type(exc).__name__)

    async def finish(
        self, db: Any, *, persist: bool, codes: tuple[str, ...] | list[str],
        history_source: str, period: int = 20,
    ) -> dict:
        from aiask_quant_core.factor_effects import digest

        # The existing unique key is (factor_name, period, ic_date). Only the
        # raw scheduled reference series owns the plain names. A requested
        # universe stays stable across dates even if observations are missing.
        universe_hash = digest(sorted(set(codes)))
        if history_source == "scheduler" and any(
            reasons.get("unreadable_ic_input") for reasons in self.reasons.values()
        ):
            history_source = "scheduler_partial"
        mode = "neutral" if self.neutralize else "raw"
        prefix = "" if history_source == "scheduler" and not self.neutralize else (
            f"batch_ic:v1:{history_source}:{mode}:{universe_hash}:"
        )
        history_names = {factor: prefix + factor for factor in self.factors}
        ic_results = {}
        skipped = []
        for horizon in self.horizons:
            signal_date = self.signal_dates.get(horizon)
            window = {
                "signal_date": signal_date.isoformat() if signal_date else None,
                "evaluation_date": self.evaluation_date.isoformat(),
            }
            horizon_ic = {}
            for factor, sample in self.samples[horizon].items():
                summary = {"sample_size": len(sample), **window}
                skip = {"factor": factor, "horizon": horizon, **summary}
                if signal_date is None or len(sample) < 10:
                    skipped.append({**skip, "reason": (
                        "unverified_session_window" if signal_date is None else "insufficient_samples"
                    )})
                    continue

                factor_vals, forward_rets, styles = map(list, zip(*sample))
                if self.neutralize:
                    from ..factor_analysis import FactorAnalyzer

                    dual = FactorAnalyzer.calculate_ic_dual(
                        factor_vals, forward_rets,
                        industry=_style_values(styles, "industry"),
                        market_cap=_style_values(styles, "market_cap"),
                        beta=_style_values(styles, "beta"),
                        enable_neutralization=True,
                    )
                    ic_val, rank_ic = dual.get("normal_ic"), dual.get("rank_ic")
                    summary["neutralization"] = dual.get("neutralization")
                else:
                    from aiask_quant_core.factor_calculator.analysis import AnalysisFactorsMixin

                    ic_data = AnalysisFactorsMixin.calculate_factor_ic(factor_vals, forward_rets)
                    ic_val, rank_ic = ic_data.get("ic"), ic_data.get("rank_ic")

                if ic_val is None or rank_ic is None or not all(map(math.isfinite, (ic_val, rank_ic))):
                    skipped.append({**skip, "reason": "undefined_correlation"})
                    continue

                horizon_ic[factor] = {**summary, "ic": float(ic_val), "rank_ic": float(rank_ic)}
                if persist:
                    await db.save_factor_ic(
                        history_names[factor], str(horizon), self.evaluation_date, ic_val, rank_ic, len(sample),
                    )
            if horizon_ic:
                ic_results[f"horizon_{horizon}"] = horizon_ic
        if f"horizon_{period}" in ic_results:
            ic_results.update(ic_results[f"horizon_{period}"])
        return {
            "ic": ic_results,
            "ic_history_source": history_source,
            "ic_history_names": history_names,
            "ic_universe_hash": universe_hash,
            "ic_skipped_count": len(skipped),
            "ic_skipped": skipped[:10],
            "ic_unmeasurable_counts": {str(h): dict(counts) for h, counts in self.reasons.items()},
        }


async def compute_batch_factors(
    request: BatchFactorRequest, *, db: Any, ic_run: BatchICRun | None = None,
    ic_history_source: str = "batch",
) -> BatchFactorResult:
    if ic_history_source not in {"batch", "daily_sync"}:
        raise ValueError("Invalid batch IC history source")
    codes = request.codes
    if not codes:
        raise ValueError("codes (list of stock codes) is required")
    factors = list(dict.fromkeys(request.factors))
    unknown = [factor for factor in factors if factor not in _BATCH_FACTORS_SUPPORTED]
    if unknown:
        raise ValueError(f"Unsupported factors for batch: {unknown}. Supported: {sorted(_BATCH_FACTORS_SUPPORTED)}")
    persist, compute_ic, period = request.persist, request.compute_ic, request.period
    horizons = tuple(dict.fromkeys(request.ic_horizons or DEFAULT_IC_HORIZONS)) if compute_ic else ()
    if any(horizon <= 0 for horizon in horizons):
        raise ValueError("IC horizons must be positive exchange-session counts")
    codes = tuple(dict.fromkeys(codes[:int(request.max_codes or 1000)]))
    computed_count = 0
    errors = []
    persist_buffer = []
    # Factors this pass could not measure, by reason. Counted rather than
    # dropped: an unmeasurable factor writes no row, and without this the run
    # would report nothing about what it skipped.
    unmeasurable_counts = Counter()
    # The date of the bars, not the date of the run. See `_factor_date_from_bars`.
    today = ic_run.evaluation_date if ic_run else await _factor_date_from_bars(db)
    if ic_run is not None and (compute_ic or factors != ic_run.factors):
        raise ValueError("Shared IC runs require matching factors and centralized finalization")
    collector = ic_run or (BatchICRun(today, horizons, factors) if horizons else None)
    # Reuse the same price read for all factors and horizons. A read failure or
    # suspension in one stock must not shift another stock's signal date.
    limit = 252 + max(collector.signal_dates, default=0) if collector else 252

    for stock_code in codes:
        try:
            klines, _source_chain = await _load_klines_with_fallback(db=db, code=stock_code, limit=limit)
            if not klines:
                errors.append({"code": stock_code, "error": "no kline data"})
                continue

            closes = _closes_by_date(klines, today)
            if collector:
                await collector.add(db, stock_code, closes)
            if today not in closes:
                unmeasurable_counts["no_bar_on_signal_date"] += len(factors)
                continue

            factor_values, reasons, _ = await _measure_at_close(
                db, stock_code, list(closes.values())[-252:], today, factors,
            )
            unmeasurable_counts.update(reasons.values())

            if factor_values:
                computed_count += 1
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

    ic_data = await collector.finish(
        db, persist=persist, period=period, codes=codes, history_source=ic_history_source,
    ) if collector and compute_ic else {
        "ic": {}, "ic_skipped_count": 0, "ic_skipped": [], "ic_unmeasurable_counts": {},
    }

    return BatchFactorResult(
        data={
            "computed_count": computed_count,
            "error_count": len(errors),
            "errors": errors[:10],
            "factors": factors,
            **ic_data,
            "unmeasurable_counts": dict(unmeasurable_counts),
            "persisted": persist,
            "store": persist,
        },
        source_chain=(
            ["db.get_klines", "db.save_factor_values", "db.save_factor_ic"]
            if persist
            else ["db.get_klines"]
        ),
    )
