"""策略工厂分级门禁。

Gate-0: 结构校验 — JSON 合法、strategy_type 合法、DSL 可编译
Gate-1: 快速筛选 — 少量代表性股票快速回测
Gate-2: 完整回测 — 仅对 Gate-1 Top-K 执行（复用 BacktestFilter）
Gate-3: 提交门禁 — 质量报告 + 风险报告 + 去重（委托 submission_gate / submitter 调用）
"""
from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from strategy_factory.domain.target_count_resolver import resolve_target_symbol_limit

from ..contracts.candidate_contract import apply_resolved_candidate_envelope
from ..contracts.trade_prediction_contract import attach_trade_prediction_context
from ..domain.constants import BACKTEST_CONCURRENCY, FACTORY_PRE_GATE_ENABLED, GATE1_PASS_RATIO
from .backtest_filter import build_target_quality_gate_summary
from .compact_contracts import (
    COMPACT_PREVIEW_LIMIT,
    compact_backtest_report as _compact_backtest_report_for_gate,
    compact_candidate_brief as _compact_gate_candidate_brief,
    compact_quality_gate_report as _compact_quality_gate_report,
)
from .quality.fast_screen import gate_1_fast_screen
from .quality.models import (
    GateResult,
    _GATE_0_BATCH_SIZE,
    _PRE_GATE_FAMILY_QUOTA_DEFAULT,
    _PRE_GATE_PER_STOCK_QUOTA_DEFAULT,
    _PRE_GATE_SIGNAL_DENSITY_MAX,
    _PRE_GATE_SIGNAL_DENSITY_MIN,
    _compat_setting,
    get_strategy_factory_package,
)
from .quality.precheck import pre_gate_screen
from .quality.ranking import (
    _gate_2_priority_score,
    _post_gate_1_target_quality_block_reason,
    _resolve_gate_2_top_k,
    _select_gate_2_candidates,
)
from .quality.reporting import (
    build_completed_gate_3_report,
    build_legacy_gate_report,
    build_pending_gate_3_report,
    finalize_gate_report,
)
from .quality.structural import (
    _VALID_STRATEGY_TYPES,
    _enrich_legacy_gate_0_candidate,
    gate_0_structural,
)
from .quality.targets import _collect_gate_1_preload_codes

logger = logging.getLogger(__name__)


async def _compat_gate_1_fast_screen(candidate: dict, db, *, kline_cache: Optional[Dict[str, list]] = None):
    return await gate_1_fast_screen(candidate, db, kline_cache=kline_cache)


@dataclass(frozen=True)
class _StructuralPass:
    gate_0_passed: list[dict]
    gate_0_failed: list[dict]
    gate_0_batch_count: int
    pre_gate_passed: list[dict]
    pre_gate_failed: list[dict]
    family_quota_limit: int
    per_stock_quota_limit: int


@dataclass(frozen=True)
class _FastPass:
    gate_1_scored: list[tuple[dict, float]]
    gate_1_failed: list[dict]
    gate_1_preload_codes: list[str]
    gate_1_kline_cache_ready: bool
    gate_1_preload_status: str
    gate_2_candidates: list[dict]


def _structural_pass(candidates, dsl_compiler) -> _StructuralPass:
    gate_0_passed: list[dict] = []
    gate_0_failed: list[dict] = []
    gate_0_batch_count = 0
    for start in range(0, len(candidates), _GATE_0_BATCH_SIZE):
        gate_0_batch_count += 1
        for candidate in candidates[start : start + _GATE_0_BATCH_SIZE]:
            prepared_candidate = apply_resolved_candidate_envelope(
                _enrich_legacy_gate_0_candidate(candidate)
            )
            candidate.clear()
            candidate.update(prepared_candidate)
            result = gate_0_structural(candidate, dsl_compiler=dsl_compiler) if dsl_compiler else gate_0_structural(candidate)
            candidate["gate_0_result"] = {"passed": result.passed, "reasons": result.reasons}
            if result.passed:
                gate_0_passed.append(candidate)
            else:
                gate_0_failed.append(candidate)

    logger.info("Gate-0: %d/%d passed structural check", len(gate_0_passed), len(candidates))

    # --- Pre-Gate ---
    pre_gate_passed: list[dict] = []
    pre_gate_failed: list[dict] = []
    family_quota_limit = max(2, min(_PRE_GATE_FAMILY_QUOTA_DEFAULT, math.ceil(len(gate_0_passed) * 0.4))) if gate_0_passed else _PRE_GATE_FAMILY_QUOTA_DEFAULT
    per_stock_quota_limit = _PRE_GATE_PER_STOCK_QUOTA_DEFAULT
    if FACTORY_PRE_GATE_ENABLED:
        seen_signatures: set[str] = set()
        family_counts: dict[str, int] = {}
        stock_counts: dict[str, int] = {}
        for candidate in gate_0_passed:
            result = pre_gate_screen(
                candidate,
                seen_signatures=seen_signatures,
                family_counts=family_counts,
                stock_counts=stock_counts,
                family_quota_limit=family_quota_limit,
                per_stock_quota_limit=per_stock_quota_limit,
            )
            candidate["pre_gate_result"] = {
                "passed": result.passed,
                "reasons": result.reasons,
                "metrics": result.metrics,
            }
            if result.passed:
                pre_gate_passed.append(candidate)
            else:
                pre_gate_failed.append(candidate)
    else:
        pre_gate_passed = list(gate_0_passed)

    logger.info(
        "Pre-Gate: %d/%d passed cheap filter",
        len(pre_gate_passed),
        len(gate_0_passed),
    )
    return _StructuralPass(
        gate_0_passed=gate_0_passed,
        gate_0_failed=gate_0_failed,
        gate_0_batch_count=gate_0_batch_count,
        pre_gate_passed=pre_gate_passed,
        pre_gate_failed=pre_gate_failed,
        family_quota_limit=family_quota_limit,
        per_stock_quota_limit=per_stock_quota_limit,
    )


async def _fast_pass(pre_gate_passed, db, backtest_filter, kline_cache) -> _FastPass:
    backtest_concurrency = int(_compat_setting("BACKTEST_CONCURRENCY", BACKTEST_CONCURRENCY) or BACKTEST_CONCURRENCY)
    sem = asyncio.Semaphore(backtest_concurrency)
    gate_1_preload_codes: list[str] = []
    gate_1_preload_status = "skipped"
    gate_1_kline_cache_ready = bool(kline_cache)
    if pre_gate_passed and hasattr(backtest_filter, "preload_klines"):
        gate_1_preload_codes = _collect_gate_1_preload_codes(pre_gate_passed)
        if gate_1_preload_codes:
            try:
                await backtest_filter.preload_klines(db, gate_1_preload_codes)
                refreshed_cache = getattr(backtest_filter, "_kline_cache", None)
                if refreshed_cache is not None:
                    kline_cache = refreshed_cache
                gate_1_kline_cache_ready = bool(kline_cache)
                gate_1_preload_status = "ready"
            except Exception as exc:
                # Retry with reduced scope (representative stocks only)
                try:
                    from ..domain.constants import REPRESENTATIVE_STOCKS as _REPR_STOCKS
                    await backtest_filter.preload_klines(db, list(_REPR_STOCKS))
                    refreshed_cache = getattr(backtest_filter, "_kline_cache", None)
                    if refreshed_cache is not None:
                        kline_cache = refreshed_cache
                    gate_1_kline_cache_ready = bool(kline_cache)
                    gate_1_preload_status = "partial_retry"
                except Exception:
                    gate_1_preload_status = f"failed:{type(exc).__name__}"
                logger.warning("Gate-1 preload failed for %d codes: %s", len(gate_1_preload_codes), exc)
        else:
            gate_1_preload_status = "no_codes"
    elif pre_gate_passed:
        gate_1_preload_status = "unsupported"
    elif FACTORY_PRE_GATE_ENABLED:
        gate_1_preload_status = "no_candidates"

    async def _screen_one(c: dict) -> tuple[dict, GateResult]:
        async with sem:
            try:
                return c, await _compat_gate_1_fast_screen(c, db, kline_cache=kline_cache)
            except Exception as exc:
                logger.warning("Gate-1 exception for %s: %s", c.get("strategy_type"), exc)
                return c, GateResult(
                    passed=False,
                    gate="gate_1",
                    reasons=[f"gate_1_exception:{type(exc).__name__}"],
                    metrics={"exception": str(exc)},
                )

    gate_1_tasks = [_screen_one(c) for c in pre_gate_passed]
    gate_1_raw = await asyncio.gather(*gate_1_tasks, return_exceptions=False)

    gate_1_scored: list[tuple[dict, float]] = []
    gate_1_failed: list[dict] = []
    for item in gate_1_raw:
        candidate, result = item
        candidate["gate_1_result"] = {
            "passed": result.passed,
            "reasons": result.reasons,
            "metrics": result.metrics,
        }
        if result.passed:
            avg_sharpe = float(result.metrics.get("avg_sharpe") or 0.0)
            candidate["gate_1_result"]["metrics"]["target_quality_summary"] = build_target_quality_gate_summary(
                candidate,
                gate_1_metrics=result.metrics,
            )
            block_reason = _post_gate_1_target_quality_block_reason(candidate, avg_sharpe)
            if block_reason:
                candidate["gate_1_result"]["passed"] = False
                candidate["gate_1_result"]["reasons"] = list(
                    dict.fromkeys([*(result.reasons or []), block_reason])
                )
                candidate["gate_1_result"]["metrics"]["post_gate_1_target_quality_block_reason"] = block_reason
                gate_1_failed.append(candidate)
                continue
            priority_score, priority_meta = _gate_2_priority_score(candidate, avg_sharpe, return_meta=True)
            candidate["gate_1_result"]["metrics"]["gate_2_priority_score"] = priority_score
            candidate["gate_1_result"]["metrics"]["gate_2_priority_meta"] = priority_meta
            gate_1_scored.append((candidate, priority_score))
        else:
            gate_1_failed.append(candidate)

    # 按综合优先级排序，进入 Gate-2 优先队列。
    gate_1_scored.sort(key=lambda x: x[1], reverse=True)
    gate1_pass_ratio = float(_compat_setting("GATE1_PASS_RATIO", GATE1_PASS_RATIO) or GATE1_PASS_RATIO)
    top_k = _resolve_gate_2_top_k(len(gate_1_scored), gate1_pass_ratio)
    gate_2_candidates = _select_gate_2_candidates(gate_1_scored, top_k)

    logger.info(
        "Gate-1: %d/%d passed fast screen, top-%d enter Gate-2 priority queue",
        len(gate_1_scored), len(pre_gate_passed), len(gate_2_candidates),
    )
    return _FastPass(
        gate_1_scored=gate_1_scored,
        gate_1_failed=gate_1_failed,
        gate_1_preload_codes=gate_1_preload_codes,
        gate_1_kline_cache_ready=gate_1_kline_cache_ready,
        gate_1_preload_status=gate_1_preload_status,
        gate_2_candidates=gate_2_candidates,
    )


def _filter_result(candidates, first: _StructuralPass, ranked: _FastPass, gate_2_passed, backtest_filter) -> dict:
    summary = {
        "input_count": len(candidates),
        "gate_0_passed": len(first.gate_0_passed),
        "gate_0_failed": len(first.gate_0_failed),
        "gate_0_batch_size": _GATE_0_BATCH_SIZE,
        "gate_0_batch_count": first.gate_0_batch_count,
        "pre_gate_passed": len(first.pre_gate_passed),
        "pre_gate_failed": len(first.pre_gate_failed),
        "gate_1_passed": len(ranked.gate_1_scored),
        "gate_1_failed": len(ranked.gate_1_failed),
        "gate_1_preload_code_count": len(ranked.gate_1_preload_codes),
        "gate_1_kline_cache_ready": ranked.gate_1_kline_cache_ready,
        "gate_2_input": len(ranked.gate_2_candidates),
        "gate_2_passed": len(gate_2_passed),
        "gate_3_pending": len(gate_2_passed),
    }
    gate_0_failed_details = [
        {"strategy_type": c.get("strategy_type"), "reasons": (c.get("gate_0_result") or {}).get("reasons")}
        for c in first.gate_0_failed[:COMPACT_PREVIEW_LIMIT]
    ]
    gate_1_failed_details = [
        {
            "strategy_type": c.get("strategy_type"),
            "reasons": (c.get("gate_1_result") or {}).get("reasons"),
            "metrics": (c.get("gate_1_result") or {}).get("metrics") or {},
        }
        for c in ranked.gate_1_failed[:COMPACT_PREVIEW_LIMIT]
    ]
    pre_gate_failed_details = [
        {
            "strategy_type": c.get("strategy_type"),
            "reasons": (c.get("pre_gate_result") or {}).get("reasons"),
            "metrics": (c.get("pre_gate_result") or {}).get("metrics") or {},
        }
        for c in first.pre_gate_failed[:COMPACT_PREVIEW_LIMIT]
    ]
    gate_2_report = _compact_backtest_report_for_gate(
        backtest_filter.get_last_report() if hasattr(backtest_filter, "get_last_report") else {}
    )
    gate_report = {
        "gate_0": {
            "passed_count": len(first.gate_0_passed),
            "failed_count": len(first.gate_0_failed),
            "batch_size": _GATE_0_BATCH_SIZE,
            "batch_count": first.gate_0_batch_count,
            "failed": gate_0_failed_details,
            "failed_preview_count": len(gate_0_failed_details),
        },
        "pre_gate": {
            "status": "completed" if FACTORY_PRE_GATE_ENABLED else "disabled",
            "passed_count": len(first.pre_gate_passed),
            "failed_count": len(first.pre_gate_failed),
            "failed": pre_gate_failed_details,
            "failed_preview_count": len(pre_gate_failed_details),
            "limits": {
                "family_quota_limit": first.family_quota_limit if FACTORY_PRE_GATE_ENABLED else None,
                "per_stock_quota_limit": first.per_stock_quota_limit if FACTORY_PRE_GATE_ENABLED else None,
                "signal_density_min": _PRE_GATE_SIGNAL_DENSITY_MIN if FACTORY_PRE_GATE_ENABLED else None,
                "signal_density_max": _PRE_GATE_SIGNAL_DENSITY_MAX if FACTORY_PRE_GATE_ENABLED else None,
            },
        },
        "gate_1": {
            "passed_count": len(ranked.gate_1_scored),
            "failed_count": len(ranked.gate_1_failed),
            "selection_mode": "priority_queue",
            "preload_status": ranked.gate_1_preload_status,
            "preload_code_count": len(ranked.gate_1_preload_codes),
            "kline_cache_ready": ranked.gate_1_kline_cache_ready,
            "failed": gate_1_failed_details,
            "failed_preview_count": len(gate_1_failed_details),
            "passed_candidates": [
                _compact_gate_candidate_brief(candidate, score=round(score, 4))
                for candidate, score in ranked.gate_1_scored[:COMPACT_PREVIEW_LIMIT]
            ],
            "passed_candidates_count": len(ranked.gate_1_scored),
            "passed_candidates_is_brief": True,
        },
        "gate_2": {
            "input_count": len(ranked.gate_2_candidates),
            "passed_count": len(gate_2_passed),
            "selection_mode": "priority_queue",
            "passed_candidates": [
                _compact_gate_candidate_brief(candidate)
                for candidate in gate_2_passed[:COMPACT_PREVIEW_LIMIT]
            ],
            "passed_candidates_count": len(gate_2_passed),
            "passed_candidates_is_brief": True,
            "report": gate_2_report,
        },
        "gate_3": build_pending_gate_3_report(len(gate_2_passed)),
        "final_decision": {
            "stage": "gate_2",
            "passed_count": len(gate_2_passed),
            "pending_submission_gate_count": len(gate_2_passed),
        },
    }

    gate_report = _compact_quality_gate_report(gate_report)

    return {
        "passed": gate_2_passed,
        "summary": summary,
        "gate_0_failed": gate_0_failed_details,
        "pre_gate_failed": pre_gate_failed_details,
        "quality_gate": gate_report,
        "gate_report": gate_report,
    }


async def run_gated_filter(
    candidates: List[dict],
    db,
    backtest_filter,
    *,
    dsl_compiler=None,
    kline_cache: Optional[Dict[str, list]] = None,
) -> Dict[str, Any]:
    """执行 Gate-0 → Gate-1 → Gate-2 全流程。

    Returns dict with:
        passed: Gate-2 通过的候选列表
        gate_0_results: Gate-0 结果
        gate_1_results: Gate-1 结果
        gate_2_results: Gate-2 结果（BacktestFilter 报告）
    """
    first = _structural_pass(candidates, dsl_compiler)
    ranked = await _fast_pass(first.pre_gate_passed, db, backtest_filter, kline_cache)
    gate_2_candidates = ranked.gate_2_candidates
    if gate_2_candidates:
        gate_2_passed = await backtest_filter.filter(gate_2_candidates, db)
    else:
        gate_2_passed = []

    logger.info("Gate-2: %d/%d passed full backtest", len(gate_2_passed), len(gate_2_candidates))
    return _filter_result(candidates, first, ranked, gate_2_passed, backtest_filter)


async def run_gated_submission_pipeline(
    candidates: List[dict],
    snapshot: dict,
    db,
    *,
    backtest_filter=None,
    deduplicator=None,
    submitter=None,
    gated_runner=None,
    dsl_compiler=None,
    kline_cache: Optional[Dict[str, list]] = None,
) -> Dict[str, Any]:
    """执行 Gate-0/1/2 → 去重 → Gate-3 的统一工厂门禁编排。"""
    factory_pkg = get_strategy_factory_package()
    backtest_filter = backtest_filter or factory_pkg.BacktestFilter()
    deduplicator = deduplicator or factory_pkg.Deduplicator()
    submitter = submitter or factory_pkg.StrategySubmitter()
    candidates = [
        attach_trade_prediction_context(candidate, snapshot=snapshot)
        for candidate in list(candidates or [])
    ]

    gate_runner = gated_runner or getattr(factory_pkg, "run_gated_filter", run_gated_filter)

    gate_run = await gate_runner(
        candidates,
        db,
        backtest_filter,
        kline_cache=kline_cache,
        **({"dsl_compiler": dsl_compiler} if dsl_compiler is not None and gated_runner is None else {}),
    )
    gate_report = _compact_quality_gate_report(
        gate_run.get("gate_report") or gate_run.get("quality_gate") or {}
    )
    passed = list(gate_run.get("passed") or [])
    unique = await deduplicator.deduplicate(passed, db)
    submit_result = await submitter.submit(unique, snapshot, db)
    final_gate_report = _compact_quality_gate_report(
        finalize_gate_report(gate_report, submit_result)
    )
    raw_backtest_report = (gate_report.get("gate_2") or {}).get("report")
    if not raw_backtest_report and hasattr(backtest_filter, "get_last_report"):
        raw_backtest_report = backtest_filter.get_last_report()
    return {
        "passed": passed,
        "unique": unique,
        "submitted": list(submit_result.get("strategies") or []),
        "gate_run": {
            "summary": dict(gate_run.get("summary") or {}),
            "gate_report": gate_report,
            "quality_gate": gate_report,
        },
        "submit_result": submit_result,
        "gate_report": final_gate_report,
        "quality_gate": final_gate_report,
        "dedup_report": (
            deduplicator.get_last_report()
            if hasattr(deduplicator, "get_last_report")
            else {}
        ),
        "backtest_report": _compact_backtest_report_for_gate(raw_backtest_report or {}),
    }
