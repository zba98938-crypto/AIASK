"""快照策略池的交易限制与结构规范化。"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Optional
from strategy_factory.api.semantic_contract import normalize_research_task_contract


def _collapsed_generation_hint(value: Any) -> str:
    return (
        str(value or "")
        .strip()
        .lower()
        .replace(" ", "")
        .replace("_", "")
        .replace("-", "")
    )


def _snapshot_pipeline_contract(research_task: Optional[dict[str, Any]]) -> dict[str, Any]:
    task = dict(research_task or {})
    task_source = str(task.get("task_source") or "").strip().lower()
    opportunity_type = str(task.get("opportunity_type") or "").strip().lower()
    validation_focus = str(task.get("validation_focus") or "").strip().lower()
    template_profile = str(task.get("template_generation_profile") or "").strip().lower()
    allowed_strategy_types = [
        str(item).strip()
        for item in list(task.get("allowed_strategy_types") or [])
        if str(item).strip()
    ]
    collapsed = _collapsed_generation_hint(
        " ".join(
            str(item or "")
            for item in (
                task.get("candidate_family"),
                task.get("factor_name"),
                task.get("candidate_name"),
                task.get("preference_reason"),
                task.get("rationale"),
            )
            if str(item or "").strip()
        )
    )
    if not template_profile:
        if any(token in collapsed for token in ("closelocation", "intradayresilience", "trendefficiency", "pullback", "quality", "stability", "quiet", "repair", "reversion")):
            template_profile = "conservative_mean_reversion"
        elif any(token in collapsed for token in ("capitalflow", "northcapital", "northbound", "fundflow", "liquidity", "turnover")):
            template_profile = "conservative_flow"
        elif any(token in collapsed for token in ("rotation", "sector", "cycle", "divergence", "breadth")):
            template_profile = "conservative_rotation"
        elif any(token in collapsed for token in ("momentum", "macross", "cross", "trend", "breakout", "gapcontinuation", "expansion", "acceleration", "volatility")):
            template_profile = "conservative_breakout"

    conservative_snapshot_task = (
        task_source == "snapshot"
        and (
            template_profile.startswith("conservative_")
            or opportunity_type in {"candidate_family_activation", "candidate_factor_activation", "factor_acceleration"}
            or validation_focus == "candidate_target_only"
        )
    )
    return {
        "conservative_snapshot_task": conservative_snapshot_task,
        "template_generation_profile": template_profile,
        "allowed_strategy_types": allowed_strategy_types,
    }


def _conservative_ma_cross_dsl(target_symbols: list[str], stock_pool: dict[str, Any], *, short_period: int, long_period: int) -> dict[str, Any]:
    metadata = {
        "target_symbols": list(target_symbols),
        "stock_pool": dict(stock_pool),
        "generation_profile": "snapshot_family_conservative",
    }
    return {
        "version": "1.0",
        "timeframe": "daily",
        "entry": {
            "all": [
                {
                    "op": "cross_above",
                    "left": {"indicator": "sma", "field": "close", "window": short_period},
                    "right": {"indicator": "sma", "field": "close", "window": long_period},
                },
                {
                    "op": "gt",
                    "left": {"field": "close"},
                    "right": {"indicator": "sma", "field": "close", "window": 20},
                },
                {
                    "op": "gt",
                    "left": {"indicator": "roc", "field": "close", "window": 20},
                    "right": {"value": 0.01},
                },
                {
                    "op": "gt",
                    "left": {"indicator": "volume_ratio", "field": "volume", "window": 20},
                    "right": {"value": 1.0},
                },
            ],
        },
        "exit": {
            "any": [
                {
                    "op": "cross_below",
                    "left": {"indicator": "sma", "field": "close", "window": short_period},
                    "right": {"indicator": "sma", "field": "close", "window": long_period},
                },
                {
                    "op": "lt",
                    "left": {"field": "close"},
                    "right": {"indicator": "sma", "field": "close", "window": 20},
                },
                {
                    "op": "lt",
                    "left": {"indicator": "roc", "field": "close", "window": 10},
                    "right": {"value": -0.012},
                },
            ],
        },
        "metadata": metadata,
    }


def _snapshot_pool_risk_contract(pool_profile: str, strategy_type: str) -> dict[str, Any]:
    profile = str(pool_profile or "").strip().lower()
    strategy_key = str(strategy_type or "").strip().lower()
    if profile == "high_vol_growth":
        if strategy_key in {"volatility_breakout", "event_structure_breakout", "momentum"}:
            return {
                "holding_horizon": {"min_days": 5, "max_days": 8},
                "trade_plan": {"exit_bias": "atr_trailing_or_time_stop"},
                "risk_rules": {
                    "stop_loss_mode": "atr_bucketed",
                    "atr_window": 14,
                    "atr_multiplier": 2.2,
                    "stop_floor_pct": 0.05,
                    "stop_loss_pct": 0.05,
                    "take_profit_pct": 0.10,
                    "time_stop_days": 8,
                    "max_holding_days": 8,
                    "position_cap_pct": 0.10,
                    "max_position_pct": 0.10,
                    "trailing_activation_r": 1.0,
                    "stop_rule_source": "atr_bucketed_high_vol_growth_breakout",
                },
            }
        return {
            "holding_horizon": {"min_days": 1, "max_days": 5},
            "trade_plan": {"exit_bias": "fast_reversion_or_time_stop"},
            "risk_rules": {
                "stop_loss_mode": "atr_bucketed",
                "atr_window": 14,
                "atr_multiplier": 1.8,
                "stop_floor_pct": 0.04,
                "stop_loss_pct": 0.04,
                "take_profit_pct": 0.08,
                "time_stop_days": 5,
                "max_holding_days": 5,
                "position_cap_pct": 0.10,
                "max_position_pct": 0.10,
                "trailing_activation_r": 1.0,
                "stop_rule_source": "atr_bucketed_high_vol_growth_reversion",
            },
        }
    if profile == "low_vol_defensive":
        return {
            "holding_horizon": {"min_days": 15, "max_days": 25},
            "trade_plan": {"exit_bias": "flow_decay_or_time_stop"},
            "risk_rules": {
                "stop_loss_mode": "atr_bucketed",
                "atr_window": 14,
                "atr_multiplier": 3.0,
                "stop_floor_pct": 0.06,
                "stop_loss_pct": 0.06,
                "take_profit_pct": 0.14,
                "time_stop_days": 25,
                "max_holding_days": 25,
                "position_cap_pct": 0.18,
                "max_position_pct": 0.18,
                "trailing_activation_r": 1.2,
                "stop_rule_source": "atr_bucketed_low_vol_defensive",
            },
        }
    if profile == "cycle_resource":
        return {
            "holding_horizon": {"min_days": 8, "max_days": 15},
            "trade_plan": {"exit_bias": "leadership_decay_or_time_stop"},
            "risk_rules": {
                "stop_loss_mode": "atr_bucketed",
                "atr_window": 14,
                "atr_multiplier": 2.5,
                "stop_floor_pct": 0.05,
                "stop_loss_pct": 0.05,
                "take_profit_pct": 0.16,
                "time_stop_days": 15,
                "max_holding_days": 15,
                "position_cap_pct": 0.14,
                "max_position_pct": 0.14,
                "trailing_activation_r": 1.1,
                "stop_rule_source": "atr_bucketed_cycle_resource",
            },
        }
    return {}


def _apply_snapshot_pool_contract(payload: dict[str, Any]) -> dict[str, Any]:
    task = normalize_research_task_contract(payload.get("research_task") or {})
    pool_profile = str(task.get("pool_profile") or payload.get("pool_profile") or "").strip().lower()
    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    if not pool_profile or not strategy_type:
        return payload
    if pool_profile == "high_vol_growth" and strategy_type == "ma_cross":
        return {}
    profile_contract = _snapshot_pool_risk_contract(pool_profile, strategy_type)
    if not profile_contract:
        return payload
    risk_rules = {
        **dict(payload.get("risk_rules") or {}),
        **dict(profile_contract.get("risk_rules") or {}),
    }
    trade_plan = {
        **dict(payload.get("trade_plan") or {}),
        **dict(profile_contract.get("trade_plan") or {}),
    }
    portfolio_spec = {
        **dict(payload.get("portfolio_spec") or {}),
        "max_position_pct": risk_rules.get("position_cap_pct") or risk_rules.get("max_position_pct"),
    }
    rule_template_contract = {
        **dict(payload.get("rule_template_contract") or {}),
        "default_risk_constraints": {
            **dict(dict(payload.get("rule_template_contract") or {}).get("default_risk_constraints") or {}),
            **dict(profile_contract.get("risk_rules") or {}),
        },
    }
    tags = list(
        dict.fromkeys(
            [
                *list(payload.get("tags") or []),
                f"pool_profile_{pool_profile}",
                "risk_contract_atr_bucketed",
            ]
        )
    )
    return {
        **payload,
        "pool_profile": pool_profile,
        "volatility_bucket": task.get("volatility_bucket") or payload.get("volatility_bucket"),
        "liquidity_bucket": task.get("liquidity_bucket") or payload.get("liquidity_bucket"),
        "family_mix_constraints": dict(task.get("family_mix_constraints") or payload.get("family_mix_constraints") or {}),
        "holding_horizon": {
            **dict(payload.get("holding_horizon") or {}),
            **dict(profile_contract.get("holding_horizon") or {}),
        },
        "trade_plan": trade_plan,
        "risk_rules": risk_rules,
        "portfolio_spec": portfolio_spec,
        "rule_template_contract": rule_template_contract,
        "position_sizing_rationale": "pool_profile_bucketed_risk",
        "market_regime_assumption": {
            "summary": f"{pool_profile} bucket uses ATR bucketed stops and horizon tuned for profile persistence.",
            "preferred_regime": pool_profile,
            "avoid_regime": "uniform_fixed_stop_loss",
        },
        "tags": tags,
    }


def _normalize_snapshot_pipeline_candidate(candidate: dict[str, Any]) -> Optional[dict[str, Any]]:
    """规整 snapshot pipeline 候选。返回 None 表示被清零。

    P0-C 可观测性:被清零时把原因写入 candidate["_generator_normalize_reject_reason"],
    供上游 _pipeline_candidate_to_spec 冒泡到 last_report(对齐 precompile reject 留底模式),
    消除"候选静默清零无痕迹"盲区。
    """
    payload = deepcopy(candidate or {})
    contract = _snapshot_pipeline_contract(payload.get("research_task"))
    payload = _apply_snapshot_pool_contract(payload)
    if not payload:
        candidate["_generator_normalize_reject_reason"] = "snapshot_pool_contract_empty"
        return None
    if not contract.get("conservative_snapshot_task"):
        return payload

    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    allowed_strategy_types = set(contract.get("allowed_strategy_types") or [])
    if allowed_strategy_types and strategy_type and strategy_type not in allowed_strategy_types:
        candidate["_generator_normalize_reject_reason"] = (
            f"strategy_type_not_in_conservative_allowlist:{strategy_type or 'unknown'}"
        )
        return None
    if strategy_type == "momentum":
        candidate["_generator_normalize_reject_reason"] = "momentum_dropped_in_conservative_snapshot_task"
        return None
    if strategy_type != "ma_cross":
        return payload

    params = dict(payload.get("params") or {})
    short_period = max(int(params.get("short_period") or 12), 12)
    long_period = max(int(params.get("long_period") or 48), 48)
    if long_period <= short_period:
        long_period = max(long_period, short_period * 4)
    target_symbols = [
        str(item).strip()
        for item in list(payload.get("target_symbols") or [])
        if str(item).strip()
    ]
    stock_pool = dict(payload.get("stock_pool") or {})
    if not stock_pool and target_symbols:
        stock_pool = {"selection_mode": "explicit", "symbols": list(target_symbols)}
    payload["params"] = {
        **params,
        "short_period": short_period,
        "long_period": long_period,
    }
    payload["dsl"] = _conservative_ma_cross_dsl(
        target_symbols,
        stock_pool,
        short_period=short_period,
        long_period=long_period,
    )
    payload["tags"] = list(
        dict.fromkeys(
            [
                *list(payload.get("tags") or []),
                "snapshot_family_conservative",
                "ma_cross_retuned",
            ]
        )
    )
    payload["description"] = str(
        payload.get("description")
        or "针对 snapshot family target pool 收紧后的长周期均线模板，优先过滤负 Sharpe 的高换手趋势信号。"
    )
    return payload
