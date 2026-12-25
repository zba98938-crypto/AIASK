"""Bounded per-code execution and ordered outcome collection for one candidate."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

logger = logging.getLogger(__name__)


@dataclass(slots=True, kw_only=True)
class CodeExecution:
    factory_pkg: Any
    candidate: dict
    db: Any
    engine: Any
    target_set: set[str]
    assumptions_kwargs: dict
    kline_cache: dict[str, list]
    kline_cache_errors: dict[str, str]
    resolve_params: Callable[..., dict]
    timeout: Callable[[], float]

    async def run(self, evaluated_codes: list[str], concurrency: int) -> list[dict]:
        semaphore = asyncio.Semaphore(concurrency)

        async def guarded(code: str) -> dict:
            async with semaphore:
                return await self.run_one(code)

        return await asyncio.gather(*(guarded(code) for code in evaluated_codes))

    async def run_one(self, code: str) -> dict:
        candidate = self.candidate
        layer = "target" if code in self.target_set else "representative"
        started_at = time.perf_counter()
        cache_hit = False
        try:
            klines = self.kline_cache.get(code)
            if klines is not None:
                cache_hit = True
            else:
                klines = await self.db.get_klines(code, limit=500)
                self.kline_cache[code] = klines or []
            if not klines or len(klines) < 100:
                error = self.kline_cache_errors.get(code)
                return {
                    "code": code,
                    "layer": layer,
                    "status": "skipped",
                    "reason": error if error else "insufficient_klines",
                    "available": len(klines or []),
                    "cache_hit": cache_hit,
                    "run_ms": round((time.perf_counter() - started_at) * 1000, 2),
                }
            try:
                # PR-S1: 单只股票回测超时保护，命中后该 code 计入 failed，释放并发槽
                _backtest_timeout = self.timeout()
                resolved_strategy_params = self.resolve_params(
                    candidate["strategy_type"], candidate["params"],
                    research_task=candidate.get("research_task"),
                )
                result = await asyncio.wait_for(
                    self.factory_pkg.asyncio.to_thread(
                        self.engine.run_backtest,
                        code,
                        klines,
                        candidate["strategy_type"],
                        {
                            **resolved_strategy_params,
                            **self.assumptions_kwargs,
                        },
                        True,
                    ),
                    timeout=_backtest_timeout,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "BacktestFilter code backtest timed out strategy_type=%s code=%s timeout=%.1fs",
                    candidate.get("strategy_type"),
                    code,
                    _backtest_timeout,
                )
                return {
                    "code": code,
                    "layer": layer,
                    "status": "failed",
                    "reason": "timeout",
                    "timeout_sec": _backtest_timeout,
                    "cache_hit": cache_hit,
                    "run_ms": round((time.perf_counter() - started_at) * 1000, 2),
                }
            if result.get("success"):
                return {
                    "code": code,
                    "layer": layer,
                    "status": "success",
                    "data": {**result["data"], "_resolved_strategy_params": resolved_strategy_params},
                    "cache_hit": cache_hit,
                    "run_ms": round((time.perf_counter() - started_at) * 1000, 2),
                }
            return {
                "code": code,
                "layer": layer,
                "status": "failed",
                "reason": str(result.get("error") or "backtest_failed"),
                "cache_hit": cache_hit,
                "run_ms": round((time.perf_counter() - started_at) * 1000, 2),
            }
        except Exception as exc:
            logger.warning(
                "BacktestFilter code backtest failed strategy_type=%s code=%s error=%s",
                candidate.get("strategy_type"),
                code,
                exc,
                exc_info=exc,
            )
            return {
                "code": code,
                "layer": layer,
                "status": "failed",
                "reason": str(exc) if str(exc).startswith("duplicate_trade_dates:") else f"exception:{type(exc).__name__}",
                "cache_hit": cache_hit,
                "run_ms": round((time.perf_counter() - started_at) * 1000, 2),
            }


@dataclass(slots=True, kw_only=True)
class CodeRuns:
    results: list[dict]
    successful_codes: list[str]
    skipped_codes: list[dict]
    failed_codes: list[dict]
    layer_results: dict[str, list[dict]]
    layer_successful_codes: dict[str, list[str]]
    code_run_ms_total: float
    kline_cache_hit_count: int
    code_run_count: int


def collect_code_runs(code_results: list[dict], merge_profile: Callable[[dict], dict]) -> CodeRuns:
    results: list[dict] = []
    successful_codes: list[str] = []
    skipped_codes: list[dict] = []
    failed_codes: list[dict] = []
    layer_results: dict[str, list[dict]] = {"target": [], "representative": []}
    layer_successful_codes: dict[str, list[str]] = {"target": [], "representative": []}
    code_run_ms_total = 0.0
    kline_cache_hit_count = 0
    for item in code_results:
        code_run_ms_total += float(item.get("run_ms") or 0.0)
        if item.get("cache_hit"):
            kline_cache_hit_count += 1
        layer = str(item.get("layer") or "representative")
        code = str(item.get("code") or "")
        if item.get("status") == "success":
            result_data = dict(item.get("data") or {})
            result_data = merge_profile(result_data)
            results.append(result_data)
            layer_results[layer].append(result_data)
            successful_codes.append(code)
            layer_successful_codes[layer].append(code)
        elif item.get("status") == "skipped":
            skipped_codes.append({
                "code": code,
                "reason": item.get("reason"),
                "available": item.get("available", 0),
                "layer": layer,
            })
        else:
            failed_codes.append({"code": code, "reason": item.get("reason"), "layer": layer})
    return CodeRuns(
        results=results,
        successful_codes=successful_codes,
        skipped_codes=skipped_codes,
        failed_codes=failed_codes,
        layer_results=layer_results,
        layer_successful_codes=layer_successful_codes,
        code_run_ms_total=code_run_ms_total,
        kline_cache_hit_count=kline_cache_hit_count,
        code_run_count=len(code_results),
    )
