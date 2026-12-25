"""Gate-0：交易契约、策略类型和可编译性。"""
from __future__ import annotations

import logging
from copy import deepcopy
from aiask_quant_core.strategy_dsl import compile_strategy_blueprint

from ...contracts.candidate_contract import (
    build_factory_backtest_assumptions,
    build_portfolio_candidate_contract,
    candidate_contract_value,
)
from .models import GateResult

logger = logging.getLogger(__name__)


_VALID_STRATEGY_TYPES = frozenset({
    "momentum", "ma_cross", "rsi",
    "value_factor", "quality_factor", "growth_factor",
    "multi_factor", "macro_timing", "dsl_rule",
    "volatility_breakout", "event_structure_breakout", "gap_fill", "mean_reversion_short",
    "sector_rotation", "north_capital_track", "margin_divergence",
})
_REQUIRED_TRADE_FIELDS = frozenset({
    "holding_horizon",
    "trade_plan",
    "risk_rules",
    "rebalance_rule",
    "portfolio_spec",
    "execution_assumptions",
    "validation_profile",
})
_LEGACY_TRADE_ENRICHMENT_REQUIRED_FIELDS = frozenset(_REQUIRED_TRADE_FIELDS - {"validation_profile"})


def _should_enrich_legacy_gate_0_candidate(candidate: dict) -> bool:
    payload = dict(candidate or {})
    if not payload:
        return False
    missing_trade_fields = [
        key for key in sorted(_REQUIRED_TRADE_FIELDS)
        if candidate_contract_value(payload, key) in (None, "", [], {})
    ]
    return bool(missing_trade_fields)


def _enrich_legacy_gate_0_candidate(candidate: dict) -> dict:
    if not _should_enrich_legacy_gate_0_candidate(candidate):
        return candidate
    payload = dict(candidate or {})
    contract_snapshot = build_portfolio_candidate_contract(payload)
    assumptions = build_factory_backtest_assumptions(payload)
    holding_horizon = dict(contract_snapshot.get("holding_horizon") or {})
    max_days = max(1, int(holding_horizon.get("max_days") or 10))
    defaults = {
        "holding_horizon": {"max_days": max_days},
        "trade_plan": {"entry_bias": "signal_confirmed", "exit_bias": "signal_or_time_stop"},
        "risk_rules": {
            "stop_loss_pct": 0.08,
            "take_profit_pct": 0.18,
            "max_holding_days": max_days,
        },
        "rebalance_rule": {"mode": "signal_rebalance"},
        "portfolio_spec": {
            "position_assumption": assumptions.position_assumption,
            "target_weight_scheme": assumptions.target_weight_scheme,
        },
        "execution_assumptions": {
            "slippage_bps": assumptions.slippage_bps,
            "commission_rate": assumptions.commission_rate,
            "tradability_filter": assumptions.tradability_filter,
            "slippage_model": assumptions.slippage_model or "fixed",
        },
        "validation_profile": dict(contract_snapshot.get("validation_profile") or {}),
    }
    enriched = dict(payload)
    params = dict(enriched.get("params") or {})
    for key in sorted(_REQUIRED_TRADE_FIELDS):
        default_value = deepcopy(defaults.get(key) or contract_snapshot.get(key))
        if candidate_contract_value(enriched, key) in (None, "", [], {}):
            enriched[key] = deepcopy(default_value)
        params.setdefault(key, deepcopy(default_value))
    enriched["params"] = params
    return enriched


def gate_0_structural(candidate: dict, *, dsl_compiler=None) -> GateResult:
    """纯同步结构校验。"""
    reasons: list[str] = []
    strategy_type = str(candidate.get("strategy_type") or "").strip()
    if not strategy_type:
        reasons.append("missing_strategy_type")
    elif strategy_type not in _VALID_STRATEGY_TYPES:
        reasons.append(f"invalid_strategy_type:{strategy_type}")

    params = candidate.get("params")
    if params is None:
        reasons.append("missing_params")
    elif not isinstance(params, dict):
        reasons.append("params_not_dict")
    elif params:
        # 检查 params 是否只包含任务元数据（无实际策略参数）
        _META_ONLY_KEYS = {
            "task_attempt_count", "task_stage_attempt_count", "candidate_local_attempt_count",
            "task_local_attempt_count", "candidate_local_selected_count", "task_local_selected_count",
            "task_network_request_count", "task_real_request_count", "task_compatibility_skip_count",
            "task_cooldown_skip_count", "task_compatibility_failure_count",
            "task_effective_response_count", "task_empty_200_response_count",
            "task_compatibility_failure_ratio", "task_effective_response_ratio",
            "task_selected_count",
        }
        actual_strategy_keys = {k for k in params.keys() if k not in _META_ONLY_KEYS}
        if not actual_strategy_keys:
            # 只有元数据，无策略参数 → 用 Spawner 补充（不阻断，只补充）
            try:
                from strategy_factory.domain.spawner import StrategySpawner
                from strategy_factory.domain.parameter_distribution_registry import (
                    ParameterDistributionRegistry,
                )
                spawner = StrategySpawner.__new__(StrategySpawner)
                default_params = spawner._legacy_varied_defaults(strategy_type, 0, snapshot=None)
                # PR-S21：优先取 task 上的 stock_profile 参数 band（更专属）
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
                    candidate["params"] = {**merged_defaults, **params}
            except Exception:
                # Not fatal: the candidate still runs, on a narrower parameter set
                # than its research task asked for. Staying silent about that made
                # "sampled the profile band" and "did not" look identical in the
                # gate output.
                logger.warning(
                    "Gate-1 parameter backfill failed for candidate %s; running with the "
                    "parameters it arrived with",
                    candidate.get("strategy_id") or candidate.get("id") or "unknown",
                    exc_info=True,
                )

    missing_trade_fields = [
        key for key in sorted(_REQUIRED_TRADE_FIELDS)
        if candidate_contract_value(candidate, key) in (None, "", [], {})
    ]
    if missing_trade_fields:
        reasons.append(f"missing_trade_fields:{','.join(missing_trade_fields)}")

    # DSL 编译检查（可选）。
    # 注意：此分支仅在 strategy_type == "dsl_rule" 时触发。自治 spawner（spawner_parts/factories.py
    # 的 _make / _preferred_fill_types）只产出具体策略族（value_factor / momentum / ma_cross / rsi /
    # quality_factor / event_structure_breakout / north_capital_track / sector_rotation / gap_fill /
    # macro_timing），从不产出 dsl_rule，故本 gate 不参与自治零产出链路。
    # 若 compile 抛 ModuleNotFoundError，属外部 DSL 提交路径或 PYTHONPATH 环境问题，非自治漏斗堵点。
    if strategy_type == "dsl_rule":
        dsl = (params or {}).get("dsl") if isinstance(params, dict) else None
        if not dsl or not isinstance(dsl, dict):
            reasons.append("dsl_rule_missing_dsl_payload")
        else:
            try:
                compiler = dsl_compiler or compile_strategy_blueprint
                compiler(candidate, tune_for_factory=True)
            except Exception as exc:
                reasons.append(f"dsl_compile_failed:{type(exc).__name__}")

    return GateResult(passed=len(reasons) == 0, gate="gate_0", reasons=reasons)
