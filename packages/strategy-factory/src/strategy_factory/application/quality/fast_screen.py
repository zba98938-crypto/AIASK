"""Gate-1：执行代表性股票或组合回测，并按绝对、相对与市场阈值判定。"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

from ...contracts.candidate_contract import (
    apply_resolved_candidate_envelope,
    build_candidate_contract_hash,
    build_factory_backtest_assumptions,
    build_portfolio_candidate_contract,
    build_tested_object_hash,
)
from ...domain.constants import BENCHMARK_ASSUMED_ANNUAL_VOLATILITY, GATE1_SHARPE_MIN
from ...domain.targets import _extract_target_codes_from_payload
from ..precompile_contract import validate_precompile_candidate_contract
from .models import GateResult, _compat_setting, _safe_float, get_strategy_factory_package
from .targets import _resolve_gate_1_codes

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Request:
    tested_codes: list[str]
    prioritized_target_codes: list[str]
    code_source: str
    validation_focus: str
    research_task: dict
    precompile_validation: Any
    precompile_summary: dict
    contract_hash: str
    tested_object_hash: str
    contract_snapshot: dict
    assumptions: Any
    sharpe_min: float


@dataclass(frozen=True)
class _Sample:
    sharpe_values: list[float]
    total_return_values: list[float]
    turnover_values: list[float]
    trade_count_values: list[float]
    max_drawdown_values: list[float]
    errors: list[str]
    market_data: dict[str, list]


def _backfill_params(candidate: dict, params: dict, strategy_type: str) -> dict:
    # ── 参数补充：LLM 生成的候选可能缺少回测所需的策略参数 ──────────
    # 检查 params 中是否有实际的策略参数（排除任务元数据字段）
    _TASK_META_KEYS = {
        "task_attempt_count", "task_stage_attempt_count", "candidate_local_attempt_count",
        "task_local_attempt_count", "candidate_local_selected_count", "task_local_selected_count",
        "task_network_request_count", "task_real_request_count", "task_compatibility_skip_count",
        "task_cooldown_skip_count", "task_compatibility_failure_count",
        "task_effective_response_count", "task_empty_200_response_count",
        "task_compatibility_failure_ratio", "task_effective_response_ratio",
        "task_selected_count",
    }
    strategy_params = {k: v for k, v in params.items() if k not in _TASK_META_KEYS}
    if not strategy_params:
        # 缺少策略参数 → 用 Spawner 的默认参数补充
        try:
            from strategy_factory.domain.spawner import StrategySpawner
            from strategy_factory.domain.parameter_distribution_registry import (
                ParameterDistributionRegistry,
            )
            spawner = StrategySpawner.__new__(StrategySpawner)
            default_params = spawner._legacy_varied_defaults(strategy_type, 0, snapshot=None)
            # PR-S21：优先用 task 上的 stock_profile 参数 band
            research_task = dict(candidate.get("research_task") or {})
            band = (
                research_task.get("param_search_space")
                or research_task.get("profile_param_band")
            )
            band_sample = ParameterDistributionRegistry.sample_from_param_band(band, idx=0)
            merged_defaults = dict(default_params or {})
            if band_sample:
                merged_defaults.update(dict(band_sample.get("params") or {}))
            if merged_defaults:
                params = {**merged_defaults, **params}
                # 写回 candidate 以便下游 Gate 使用
                candidate["params"] = params
        except Exception:
            # Same disclosure as the Gate-1 backfill above: the candidate proceeds
            # with the parameters it arrived with, and that fact is recorded.
            logger.warning(
                "Parameter backfill failed for candidate %s; running with the parameters "
                "it arrived with",
                candidate.get("strategy_id") or candidate.get("id") or "unknown",
                exc_info=True,
            )
    return params


async def _run_sample(tested_codes, db, kline_cache, factory_pkg, strategy_type, params) -> _Sample:
    sharpe_values: list[float] = []
    total_return_values: list[float] = []
    turnover_values: list[float] = []
    trade_count_values: list[float] = []
    max_drawdown_values: list[float] = []
    errors: list[str] = []
    market_data: dict[str, list] = {}

    for code in tested_codes:
        try:
            if kline_cache and code in kline_cache:
                klines = kline_cache[code]
            else:
                klines = await db.get_klines(code, limit=250)
            if not klines or len(klines) < 30:
                errors.append(f"{code}:insufficient_klines")
                continue
            market_data[code] = list(klines)
        except Exception as exc:
            errors.append(f"{code}:{type(exc).__name__}")

    if len(market_data) > 1:
        portfolio_runner = getattr(factory_pkg.BacktestEngine, "run_portfolio_backtest", None)
        if not callable(portfolio_runner):
            errors.append("portfolio_contract_runner_unavailable")
        else:
            try:
                result = await asyncio.to_thread(
                    portfolio_runner,
                    market_data,
                    strategy_type,
                    params,
                )
                payload = dict(result.get("data") or {}) if isinstance(result, dict) else {}
                if not isinstance(result, dict) or not result.get("success"):
                    raise ValueError((result or {}).get("error") or "portfolio_backtest_failed")
                sharpe = float(payload.get("sharpe_ratio") or payload.get("sharpe") or 0.0)
                sharpe_values.append(sharpe)
                if payload.get("total_return") is not None:
                    total_return_values.append(_safe_float(payload.get("total_return"), 0.0))
                if payload.get("turnover_proxy") is not None:
                    turnover_values.append(_safe_float(payload.get("turnover_proxy"), 0.0))
                if payload.get("trades_count") is not None:
                    trade_count_values.append(_safe_float(payload.get("trades_count"), 0.0))
                if payload.get("max_drawdown") is not None:
                    max_drawdown_values.append(abs(_safe_float(payload.get("max_drawdown"), 0.0)))
            except Exception as exc:
                errors.append(f"portfolio_contract:{type(exc).__name__}")
    else:
        for code, klines in market_data.items():
            try:
                BacktestEngine = factory_pkg.BacktestEngine
                result = await asyncio.to_thread(
                    BacktestEngine.run_backtest,
                    code,
                    klines,
                    strategy_type,
                    params,
                )
                payload = dict(result.get("data") or {}) if isinstance(result, dict) else {}
                if not isinstance(result, dict) or not result.get("success"):
                    raise ValueError((result or {}).get("error") or "backtest_failed")
                sharpe = float(payload.get("sharpe_ratio") or payload.get("sharpe") or 0.0)
                sharpe_values.append(sharpe)
                if payload.get("total_return") is not None:
                    total_return_values.append(_safe_float(payload.get("total_return"), 0.0))
                if payload.get("turnover_proxy") is not None:
                    turnover_values.append(_safe_float(payload.get("turnover_proxy"), 0.0))
                if payload.get("trades_count") is not None:
                    trade_count_values.append(_safe_float(payload.get("trades_count"), 0.0))
                if payload.get("max_drawdown") is not None:
                    max_drawdown_values.append(abs(_safe_float(payload.get("max_drawdown"), 0.0)))
            except Exception as exc:
                errors.append(f"{code}:{type(exc).__name__}")
    return _Sample(
        sharpe_values=sharpe_values,
        total_return_values=total_return_values,
        turnover_values=turnover_values,
        trade_count_values=trade_count_values,
        max_drawdown_values=max_drawdown_values,
        errors=errors,
        market_data=market_data,
    )


def _unavailable(request: _Request, sample: _Sample) -> GateResult:
    return GateResult(
        passed=False,
        gate="gate_1",
        reasons=["no_backtest_results", *sample.errors],
        metrics={
            "tested_codes": request.tested_codes,
            "target_codes": request.prioritized_target_codes,
            "code_source": request.code_source,
            "validation_focus": request.validation_focus,
            "primary_validation_layer": (
                "combined"
                if request.validation_focus == "broad_generalization"
                else "target"
            ),
            "validation_contract_mode": (
                "portfolio_contract_fast_screen"
                if len(request.tested_codes) > 1
                else "single_code_fast_screen"
            ),
            "validation_scope": "fast_screen",
            "stage_role": "fast_screen",
            "contract_gate_status": "passed" if request.precompile_validation.contract_completeness_ok else "failed",
            "contract_gate": request.precompile_summary,
            "event_window_config": {
                "event_window": dict(request.research_task.get("event_window") or {}),
                "estimation_window": dict(request.research_task.get("estimation_window") or {}),
                "holding_window": dict(request.research_task.get("holding_window") or {}),
            },
            "contamination_summary": {
                "validation_focus": request.validation_focus,
                "representative_included": bool([code for code in request.tested_codes if code not in request.prioritized_target_codes]),
                "representative_code_count": len([code for code in request.tested_codes if code not in request.prioritized_target_codes]),
            },
            "candidate_contract_hash": request.contract_hash,
            "tested_object_hash": request.tested_object_hash,
            "candidate_contract_snapshot": request.contract_snapshot,
            "backtest_assumptions": request.assumptions.to_audit_dict(),
            "tested_code_count": len(request.tested_codes),
            "eligible_code_count": len(sample.market_data),
            "sharpe_values": [],
        },
    )


def _benchmark(market_data):
    # ══════════════════════════════════════════════════════════════════════════
    # 自适应门控评估（阶段 2-4 实现）
    # ══════════════════════════════════════════════════════════════════════════

    # ── 阶段 2: Benchmark-Relative Sharpe ──────────────────────────────────
    # 计算同期 Buy-and-Hold 基准收益
    benchmark_returns = []
    for code, klines in market_data.items():
        if klines and len(klines) >= 2:
            first_close = float(klines[0].get("close") or klines[0].get("Close") or 0)
            last_close = float(klines[-1].get("close") or klines[-1].get("Close") or 0)
            if first_close > 0:
                benchmark_returns.append(last_close / first_close - 1.0)
    avg_benchmark_return = sum(benchmark_returns) / len(benchmark_returns) if benchmark_returns else 0.0
    # 简化基准 Sharpe 估算：年化收益 / 假设波动率。
    #
    # 波动率是假设值而非观测量，故提取为命名常量。原式的 `else 0.0` 分支已删除：
    # 分子为 0 时商本来就是 0.0，该分支与主表达式等价——是冗余，不是兜底。把它
    # 当作"缺失时兜底"会误判严重度，所以这里按实际性质处理。
    trading_days = len(list(market_data.values())[0]) if market_data else 250
    annualization = 252.0 / max(trading_days, 1)
    benchmark_sharpe = (
        avg_benchmark_return * annualization
    ) / BENCHMARK_ASSUMED_ANNUAL_VOLATILITY
    return avg_benchmark_return, benchmark_sharpe


def _combined_score(sample: _Sample, avg_sharpe, avg_benchmark_return, excess_sharpe):
    # ── 阶段 4: 多维度综合评分 ─────────────────────────────────────────────
    multi_score = 0.0

    # 维度 1: 超额收益（30 分）
    avg_total_return = sum(sample.total_return_values) / len(sample.total_return_values) if sample.total_return_values else 0.0
    excess_return = avg_total_return - avg_benchmark_return
    if excess_return > 0.05:
        multi_score += 30
    elif excess_return > 0.0:
        multi_score += 20
    elif excess_return > -0.03:
        multi_score += 10

    # 维度 2: 交易质量（25 分）— 有交易且 Sharpe 不是极端负值
    avg_trades = sum(sample.trade_count_values) / len(sample.trade_count_values) if sample.trade_count_values else 0.0
    if avg_trades >= 3 and avg_sharpe > -1.0:
        multi_score += 25
    elif avg_trades >= 1:
        multi_score += 10

    # 维度 3: 风险控制（20 分）
    avg_mdd = sum(sample.max_drawdown_values) / len(sample.max_drawdown_values) if sample.max_drawdown_values else 0.0
    if avg_mdd < 0.10:
        multi_score += 20
    elif avg_mdd < 0.20:
        multi_score += 12
    elif avg_mdd < 0.30:
        multi_score += 5

    # 维度 4: 相对表现（15 分）
    if excess_sharpe >= 0.20:
        multi_score += 15
    elif excess_sharpe >= 0.05:
        multi_score += 10
    elif excess_sharpe >= 0.0:
        multi_score += 5

    # 维度 5: 信号稳定性（10 分）
    if 3 <= avg_trades <= 50:
        multi_score += 10
    elif avg_trades > 0:
        multi_score += 5
    return multi_score, avg_total_return, avg_trades, avg_mdd


def _score_sample(request: _Request, sample: _Sample, candidate: dict) -> GateResult:
    avg_sharpe = sum(sample.sharpe_values) / len(sample.sharpe_values)
    target_sample_count = len(request.prioritized_target_codes)
    research_target_count = len(_extract_target_codes_from_payload(candidate, limit=12))
    target_sample_ratio = round(target_sample_count / max(1, research_target_count), 4) if research_target_count > 0 else None
    avg_benchmark_return, benchmark_sharpe = _benchmark(sample.market_data)
    excess_sharpe = avg_sharpe - benchmark_sharpe
    excess_sharpe_min = 0.10  # 策略需超越基准 0.10

    # ── 阶段 3: Regime-Aware 动态阈值 ─────────────────────────────────────
    if avg_benchmark_return > 0.10:
        regime = "bull"
        regime_sharpe_min = 0.30
    elif avg_benchmark_return < -0.05:
        regime = "bear"
        regime_sharpe_min = -0.50  # 熊市中亏得少就行
    else:
        regime = "neutral"
        regime_sharpe_min = 0.10
    multi_score, avg_total_return, avg_trades, avg_mdd = _combined_score(
        sample, avg_sharpe, avg_benchmark_return, excess_sharpe,
    )
    # ── 综合判定：三种方式任一通过即可 ─────────────────────────────────────
    passed_absolute = avg_sharpe >= request.sharpe_min                    # 原始绝对阈值
    passed_relative = excess_sharpe >= excess_sharpe_min          # 相对基准
    passed_regime = avg_sharpe >= regime_sharpe_min               # 市场状态自适应
    passed_multi = multi_score >= 45                              # 多维度综合

    passed = passed_absolute or passed_relative or passed_regime or passed_multi

    # 构建失败原因
    gate_1_reasons = []
    if not passed:
        gate_1_reasons.append(f"avg_sharpe_{avg_sharpe:.4f}_below_{request.sharpe_min}")
        gate_1_reasons.append(f"excess_sharpe_{excess_sharpe:.4f}_below_{excess_sharpe_min}")
        gate_1_reasons.append(f"regime_{regime}_sharpe_below_{regime_sharpe_min}")
        gate_1_reasons.append(f"multi_score_{multi_score:.0f}_below_45")

    return GateResult(
        passed=passed,
        gate="gate_1",
        reasons=gate_1_reasons,
        metrics={
            "tested_codes": request.tested_codes,
            "target_codes": request.prioritized_target_codes,
            "target_sample_count": target_sample_count,
            "research_target_count": research_target_count,
            "target_sample_ratio": target_sample_ratio,
            "code_source": request.code_source,
            "validation_focus": request.validation_focus,
            "primary_validation_layer": (
                "combined"
                if request.validation_focus == "broad_generalization"
                else "target"
            ),
            "validation_contract_mode": (
                "portfolio_contract_fast_screen"
                if len(request.tested_codes) > 1
                else "single_code_fast_screen"
            ),
            "validation_scope": "fast_screen",
            "stage_role": "fast_screen",
            "contract_gate_status": "passed" if request.precompile_validation.contract_completeness_ok else "failed",
            "contract_gate": request.precompile_summary,
            "tested_code_count": len(request.tested_codes),
            "eligible_code_count": len(sample.market_data),
            "sharpe_values": [round(v, 4) for v in sample.sharpe_values],
            "avg_sharpe": round(avg_sharpe, 4),
            "avg_total_return": round(avg_total_return, 6),
            "avg_turnover_proxy": round(sum(sample.turnover_values) / len(sample.turnover_values), 4) if sample.turnover_values else 0.0,
            "avg_trades_count": round(avg_trades, 4),
            "avg_max_drawdown": round(avg_mdd, 6),
            "threshold": request.sharpe_min,
            # 自适应门控指标
            "adaptive_gate": {
                "benchmark_sharpe": round(benchmark_sharpe, 4),
                "excess_sharpe": round(excess_sharpe, 4),
                "excess_sharpe_min": excess_sharpe_min,
                "regime": regime,
                "regime_sharpe_min": regime_sharpe_min,
                "multi_score": round(multi_score, 1),
                "multi_score_threshold": 45,
                "passed_absolute": passed_absolute,
                "passed_relative": passed_relative,
                "passed_regime": passed_regime,
                "passed_multi": passed_multi,
                "avg_benchmark_return": round(avg_benchmark_return, 6),
            },
            "error_count": len(sample.errors),
            "errors": sample.errors,
            "candidate_contract_hash": request.contract_hash,
            "tested_object_hash": request.tested_object_hash,
            "candidate_contract_snapshot": request.contract_snapshot,
            "backtest_assumptions": request.assumptions.to_audit_dict(),
            "event_window_config": {
                "event_window": dict(request.research_task.get("event_window") or {}),
                "estimation_window": dict(request.research_task.get("estimation_window") or {}),
                "holding_window": dict(request.research_task.get("holding_window") or {}),
            },
            "contamination_summary": {
                "validation_focus": request.validation_focus,
                "representative_included": bool([code for code in request.tested_codes if code not in request.prioritized_target_codes]),
                "representative_code_count": len([code for code in request.tested_codes if code not in request.prioritized_target_codes]),
            },
        },
    )


async def gate_1_fast_screen(
    candidate: dict,
    db,
    *,
    kline_cache: Optional[Dict[str, list]] = None,
) -> GateResult:
    """用少量代表性股票做快速回测，Sharpe ≥ GATE1_SHARPE_MIN 即通过。"""
    candidate = apply_resolved_candidate_envelope(candidate)
    factory_pkg = get_strategy_factory_package()
    contract_snapshot = build_portfolio_candidate_contract(candidate)
    contract_hash = build_candidate_contract_hash(contract=contract_snapshot)
    tested_object_hash = str(candidate.get("tested_object_hash") or "").strip() or build_tested_object_hash(candidate)
    strategy_type = str(contract_snapshot.get("strategy_type") or candidate.get("strategy_type") or "momentum")
    assumptions = build_factory_backtest_assumptions(candidate)
    params = {
        **dict(candidate.get("params") or {}),
        **assumptions.to_backtest_kwargs(),
    }
    params = _backfill_params(candidate, params, strategy_type)
    sharpe_min = float(_compat_setting("GATE1_SHARPE_MIN", GATE1_SHARPE_MIN) or GATE1_SHARPE_MIN)
    codes, prioritized_target_codes, code_source, validation_focus, research_task = _resolve_gate_1_codes(candidate)
    precompile_validation = validate_precompile_candidate_contract(
        candidate,
        research_task=research_task,
        source="gate_1_fast_screen",
    )
    precompile_summary = precompile_validation.to_dict()
    tested_codes = (
        list(prioritized_target_codes)
        if validation_focus != "broad_generalization" and prioritized_target_codes
        else list(codes)
    )
    if not precompile_validation.contract_completeness_ok:
        contract_reasons = list(precompile_validation.contract_reject_reasons or ["contract_incomplete"])
        return GateResult(
            passed=False,
            gate="gate_1",
            reasons=contract_reasons,
            metrics={
                "tested_codes": tested_codes,
                "target_codes": prioritized_target_codes,
                "code_source": code_source,
                "validation_focus": validation_focus,
                "primary_validation_layer": (
                    "combined"
                    if validation_focus == "broad_generalization"
                    else "target"
                ),
                "validation_contract_mode": "contract_fast_screen",
                "validation_scope": "fast_screen",
                "stage_role": "fast_screen",
                "contract_gate_status": "failed",
                "contract_gate": precompile_summary,
                "candidate_contract_hash": contract_hash,
                "tested_object_hash": tested_object_hash,
                "candidate_contract_snapshot": contract_snapshot,
                "backtest_assumptions": assumptions.to_audit_dict(),
                "tested_code_count": len(tested_codes),
                "eligible_code_count": 0,
                "sharpe_values": [],
            },
        )

    request = _Request(
        tested_codes=tested_codes,
        prioritized_target_codes=prioritized_target_codes,
        code_source=code_source,
        validation_focus=validation_focus,
        research_task=research_task,
        precompile_validation=precompile_validation,
        precompile_summary=precompile_summary,
        contract_hash=contract_hash,
        tested_object_hash=tested_object_hash,
        contract_snapshot=contract_snapshot,
        assumptions=assumptions,
        sharpe_min=sharpe_min,
    )
    sample = await _run_sample(tested_codes, db, kline_cache, factory_pkg, strategy_type, params)
    if not sample.sharpe_values:
        return _unavailable(request, sample)
    return _score_sample(request, sample, candidate)
