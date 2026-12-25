"""Futures calendar-spread research adapter for SC crude oil.

This module keeps the futures research path separate from the stock-oriented
factory backtest runtime. It rebuilds the SC curve from local spread inputs,
runs directional / spread backtests, produces Gate-3 candidate bundles, and
prepares a structured research_context payload that can be injected into the
existing StrategyLLMProvider.
"""
from __future__ import annotations

import asyncio
import logging
import numpy as np
import pandas as pd
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any
from aiask_quant_core.runtime_paths import project_path

from ..contracts.dependencies import RuntimeProviders
from .research.calendar.candidates import CalendarCandidates
from .research.calendar.evaluation import CalendarEvaluation
from .research.calendar.metrics import (
    _round_dict_values,
    _safe_float,
    _safe_int,
    _to_ohlcv_projection,
)
from .research.calendar.models import (
    CAPITAL_BUCKETS,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_SC_DATA_PATH,
    DEFAULT_SC_MEMO_PATH,
    DEFAULT_SC_NOTES_PATH,
    DEFAULT_SC_PACK_DIR,
    ExecutionProfile,
    GENERALIZATION_UNDERLYINGS,
    SpreadConfig,
    StrategyResult,
    TrendConfig,
)
from .research.calendar.reports import CalendarReports, _ensure_output_dir

logger = logging.getLogger(__name__)


def _load_optional_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except Exception as _swallowed:
        logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
        return ""


class FuturesCalendarResearchAdapter(CalendarEvaluation, CalendarCandidates, CalendarReports):
    """Local SC futures calendar adapter with report / candidate outputs."""

    def __init__(
        self,
        *,
        data_path: Path = DEFAULT_SC_DATA_PATH,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        memo_path: Path = DEFAULT_SC_MEMO_PATH,
        notes_path: Path = DEFAULT_SC_NOTES_PATH,
        providers: RuntimeProviders | None = None,
    ) -> None:
        self.providers = providers or RuntimeProviders()
        self.data_path = Path(data_path)
        self.output_dir = project_path(output_dir, name="calendar research output")
        self.memo_path = Path(memo_path)
        self.notes_path = Path(notes_path)
        self._memo_text = _load_optional_text(self.memo_path)
        self._notes_text = _load_optional_text(self.notes_path)
        self._contract_lookup_cache: dict[int, tuple[list[dict[str, float]], list[dict[str, int]]]] = {}

    def _materialize_result(
        self,
        frame: pd.DataFrame,
        *,
        family: str,
        ranked_item: dict[str, Any],
    ) -> StrategyResult:
        config = ranked_item["config"]
        execution_profile = ranked_item["execution_profile"]
        backtest = ranked_item["backtest"]
        capacity_panel = self._stress_test(
            frame,
            family=family,
            config=config,
            execution_profile=execution_profile,
        )
        candidate, raw_dsl, compiled_dsl = self._build_candidate(
            frame,
            family=family,
            config=config,
            execution_profile=execution_profile,
            backtest=backtest,
            capacity_panel=capacity_panel,
        )
        return StrategyResult(
            family=family,
            strategy_code=config.strategy_code,
            name=candidate["name"],
            config=asdict(config),
            execution_profile=asdict(execution_profile),
            summary=_round_dict_values(backtest["summary"]),
            regime_panel=_round_dict_values(backtest["regime_panel"]),
            capacity_panel=_round_dict_values({"rows": capacity_panel}).get("rows", []),
            trades=[_round_dict_values(trade) for trade in backtest["trades"]],
            candidate=_round_dict_values(candidate),
            raw_dsl=_round_dict_values(raw_dsl),
            compiled_dsl=_round_dict_values(compiled_dsl),
        )
    def build_research_context(
        self,
        results: list[StrategyResult],
        *,
        top_rankings: dict[str, list[dict[str, Any]]],
    ) -> dict[str, Any]:
        strategy_blocks = []
        for result in results:
            strategy_blocks.append(
                {
                    "strategy_code": result.strategy_code,
                    "name": result.name,
                    "family": result.family,
                    "instrument_profile": deepcopy(result.candidate.get("instrument_profile") or {}),
                    "parameters": deepcopy(result.config),
                    "summary": deepcopy(result.summary),
                    "execution_assumptions": deepcopy(result.candidate.get("execution_assumptions") or {}),
                    "failure_mode": deepcopy((result.candidate.get("hypothesis_artifact") or {}).get("failure_mode") or {}),
                }
            )
        leaderboard = []
        for family, items in top_rankings.items():
            for rank, item in enumerate(items[:5], start=1):
                summary = dict(item["backtest"]["summary"] or {})
                leaderboard.append(
                    {
                        "family": family,
                        "rank": rank,
                        "strategy_code": item["config"].strategy_code,
                        "annualized_return": round(_safe_float(summary.get("annualized_return")), 6),
                        "post_cost_sharpe": round(_safe_float(summary.get("post_cost_sharpe")), 6),
                        "max_drawdown": round(_safe_float(summary.get("max_drawdown")), 6),
                        "trade_count": _safe_int(summary.get("trade_count")),
                        "alpha_decay": round(_safe_float(summary.get("alpha_decay")), 6),
                    }
                )
        generalization_seed = {
            "logic_abstraction": [
                "稳定 backwardation + 近端不出现极端升水时，远月 carry 与趋势延续可以共振。",
                "spread z-score 回落但曲线单调性未破坏时，买近抛远更适合作为主交易方向。",
                "容量评估必须把 far-month 流动性折扣、gross margin 与交割保护同时纳入。",
            ],
            "failure_modes": [
                "现货持续弱势导致近端异常升水，期限结构反转。",
                "极端行情下单边趋势主导，短 spread 方向风险急剧放大。",
                "远月流动性恶化使得成本和回撤同步恶化。",
            ],
        }
        return {
            "strategy_context": {
                "adapter_name": "futures_calendar_research_adapter",
                "underlying": "SC",
                "objective_profile": "high_precision",
                "trade_density_preference": "low",
                "data_path": str(self.data_path),
                "window": {"start": "2018-07-26", "end": "2025-02-19"},
                "memo_summary": self._memo_text[:800],
                "roll_rule_summary": self._notes_text[:500],
                "strategies": strategy_blocks,
            },
            "backtest_summary": {
                "leaderboard": leaderboard,
                "selection_rule": (
                    "先筛 annualized_return>10% 且 trade_count>=6；"
                    "若无候选达标，则回退为按 annualized_return / post_cost_sharpe / win_rate / drawdown / trade_count 选最优候选。"
                ),
            },
            "regime_panel": {
                result.strategy_code: deepcopy(result.regime_panel)
                for result in results
            },
            "capacity_panel": {
                result.strategy_code: deepcopy(result.capacity_panel)
                for result in results
            },
            "generalization_seed": generalization_seed,
        }

    @staticmethod
    def _generalization_report(enable_online_validation: bool) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        history_lookup: dict[str, Any] = {}
        fee_lookup: dict[str, Any] = {}
        if enable_online_validation:
            # PR-DQ5: 不直接调用外部 API。期货手续费和历史数据应从本地缓存读取。
            # 当本地无缓存时优雅降级（空 dict），不阻塞流程。
            import logging as _logging
            _logging.getLogger(__name__).debug(
                "futures_calendar_research: online_validation requested but external API calls disabled per data quality policy"
            )
        for code, label in GENERALIZATION_UNDERLYINGS:
            history = history_lookup.get(code)
            fee_row = fee_lookup.get(code) or fee_lookup.get(f"{code}0") or {}
            history_ok = isinstance(history, pd.DataFrame) and not history.empty and len(history) >= 120
            fee_ok = bool(fee_row)
            validation_mode = (
                "light_online_validation"
                if enable_online_validation and history_ok
                else "candidate_generation_only"
            )
            rows.append(
                {
                    "underlying": code,
                    "name": label,
                    "validation_mode": validation_mode,
                    "history_available": bool(history_ok),
                    "fee_available": bool(fee_ok),
                    "light_logic_fit": "stable_curve_needed",
                    "notes": (
                        "在线历史与费用可用，保留为轻量验证种子。"
                        if validation_mode == "light_online_validation"
                        else "保留候选生成 + 轻量逻辑验证，不阻断 SC 主闭环。"
                    ),
                }
            )
        return {"rows": rows}

    async def _llm_optimize_candidates(
        self,
        *,
        research_context: dict[str, Any],
        baseline_candidates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        load_provider = self.providers.strategy_llm_provider_loader
        provider = load_provider() if load_provider is not None else None
        if provider is None or not provider.is_enabled():
            return {
                "status": "provider_disabled",
                "reason": "StrategyLLMProvider is not configured in the current environment.",
                "candidates": baseline_candidates,
            }
        task = {
            "task_id": "sc_calendar_llm_refine",
            "task_source": "snapshot",
            "opportunity_type": "futures_calendar_refine",
            "target_symbols": ["SC"],
            "preferred_strategy_types": ["dsl_rule", "open_dsl"],
            "allowed_strategy_types": ["dsl_rule", "open_dsl"],
            "validation_focus": "candidate_target_only",
        }
        llm_timeout_sec = min(max(_safe_float(getattr(provider.config, "connect_timeout_sec", 5.0), 5.0) + 2.0, 5.0), 8.0)
        try:
            provider_payload = await asyncio.wait_for(
                provider.generate_candidates(
                    snapshot={"underlying": "SC"},
                    market_frame=_to_ohlcv_projection(pd.Series(np.linspace(1.0, 2.0, 80))),
                    research_context=research_context,
                    parent_strategies=baseline_candidates,
                    history_summary=[],
                    research_task=task,
                    limit=2,
                ),
                timeout=llm_timeout_sec,
            )
        except asyncio.TimeoutError:
            return {
                "status": "provider_timeout",
                "reason": f"StrategyLLMProvider did not respond within {llm_timeout_sec:.1f}s; fallback to baseline candidates.",
                "candidates": baseline_candidates,
            }
        except Exception as exc:
            return {
                "status": "provider_failed",
                "reason": str(exc),
                "candidates": baseline_candidates,
            }
        candidates = list((provider_payload or {}).get("candidates") or [])
        return {
            "status": "provider_succeeded" if candidates else "provider_empty",
            "reason": None,
            "candidates": candidates or baseline_candidates,
            "provider_metrics": dict((provider_payload or {}).get("request_metrics") or {}),
        }

    async def run(
        self,
        *,
        enable_online_generalization: bool = False,
    ) -> dict[str, Any]:
        output_dir = _ensure_output_dir(self.output_dir)
        frame = self.add_features(self.load_curve_frame(self.data_path))
        trend_ranked = self._rank_results(self._run_trend_grid(frame, capital=1_000_000.0))
        spread_ranked = self._rank_results(self._run_spread_grid(frame, capital=1_000_000.0))
        trend_result = self._materialize_result(frame, family="trend", ranked_item=trend_ranked[0])
        spread_result = self._materialize_result(frame, family="spread", ranked_item=spread_ranked[0])
        research_context = self.build_research_context(
            [trend_result, spread_result],
            top_rankings={"trend": trend_ranked, "spread": spread_ranked},
        )
        llm_bundle = await self._llm_optimize_candidates(
            research_context=research_context,
            baseline_candidates=[trend_result.candidate, spread_result.candidate],
        )
        generalization_report = self._generalization_report(
            enable_online_validation=enable_online_generalization,
        )
        output_paths = self._write_reports(
            output_dir=output_dir,
            trend_result=trend_result,
            spread_result=spread_result,
            top_rankings={"trend": trend_ranked, "spread": spread_ranked},
            research_context=research_context,
            llm_bundle=llm_bundle,
            generalization_report=generalization_report,
        )
        return {
            "output_dir": str(output_dir),
            "trend": asdict(trend_result),
            "spread": asdict(spread_result),
            "research_context": research_context,
            "llm_bundle": llm_bundle,
            "generalization_report": generalization_report,
            "output_paths": output_paths,
        }


__all__ = [
    "CAPITAL_BUCKETS",
    "DEFAULT_OUTPUT_DIR",
    "DEFAULT_SC_PACK_DIR",
    "DEFAULT_SC_DATA_PATH",
    "FuturesCalendarResearchAdapter",
]
