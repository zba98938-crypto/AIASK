"""趋势与价差候选、DSL、成本假设和证据的构造。"""
from __future__ import annotations

import math
import pandas as pd
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from aiask_quant_core.strategy_dsl import compile_strategy_blueprint

from .metrics import _safe_float, _safe_int, _to_ohlcv_projection
from .models import ExecutionProfile, SpreadConfig, TrendConfig


@dataclass(frozen=True)
class _CandidateDraft:
    strategy_name: str
    signal_series: pd.Series
    instrument_profile: dict[str, Any]
    raw_dsl: dict[str, Any]
    trade_plan: dict[str, Any]
    prediction_contract: dict[str, Any]
    portfolio_spec: dict[str, Any]
    position_sizing: dict[str, Any]
    holding_horizon: dict[str, Any]
    risk_rules: dict[str, Any]
    rebalance_rule: dict[str, Any]
    hypothesis_text: str


class CalendarCandidates:
    @staticmethod
    def _instrument_profile_from_series(
        *,
        series: pd.Series,
        underlying: str,
        curve_legs: list[dict[str, Any]],
        roll_rule: dict[str, Any],
    ) -> dict[str, Any]:
        close = pd.Series(series).dropna().astype(float)
        returns = close.pct_change().dropna()
        if close.empty or returns.empty:
            return {
                "asset_class": "futures",
                "underlying": underlying,
                "curve_legs": deepcopy(curve_legs),
                "roll_rule": deepcopy(roll_rule),
                "measurement_source": "sc_calendar_research_adapter",
                "measured_profile_complete": False,
                "board_bucket": "futures",
                "symbol": underlying,
            }
        annual_volatility = float(returns.std(ddof=1) * math.sqrt(252))
        abs_returns = returns.abs()
        gap_p95 = float(abs_returns.quantile(0.95))
        atr14_pct = float(abs_returns.rolling(14, min_periods=5).mean().dropna().mean() or abs_returns.mean())
        intraday_range_p90 = float(abs_returns.quantile(0.90))
        direction = close.diff(60).iloc[-1] if len(close) > 61 else close.diff().sum()
        path = close.diff().abs().rolling(60, min_periods=10).sum().iloc[-1] if len(close) > 61 else close.diff().abs().sum()
        path_value = _safe_float(path)
        trend_efficiency = float(abs(direction) / path_value) if path_value > 0 else 0.0
        return {
            "asset_class": "futures",
            "underlying": underlying,
            "curve_legs": deepcopy(curve_legs),
            "roll_rule": deepcopy(roll_rule),
            "annual_volatility_realized_252d": annual_volatility,
            "annual_volatility": annual_volatility,
            "atr14_pct_realized": atr14_pct,
            "atr14_pct": atr14_pct,
            "gap_p95_realized": gap_p95,
            "gap_p95": gap_p95,
            "intraday_range_p90": intraday_range_p90,
            "trend_efficiency_60d_realized": trend_efficiency,
            "trend_efficiency_60d": trend_efficiency,
            "turnover_median": 1.0,
            "volume_ratio_p80": 1.0,
            "volume_ratio_p90": 1.0,
            "turnover_rate_p80": 1.0,
            "turnover_rate_p90": 1.0,
            "measurement_source": "sc_calendar_research_adapter",
            "measurement_sources": {
                "annual_volatility_realized_252d": "research_adapter",
                "atr14_pct_realized": "research_adapter",
                "gap_p95_realized": "research_adapter",
                "intraday_range_p90": "research_adapter",
                "trend_efficiency_60d_realized": "research_adapter",
                "volume_ratio_p80": "research_adapter_proxy",
                "volume_ratio_p90": "research_adapter_proxy",
                "turnover_rate_p80": "research_adapter_proxy",
                "turnover_rate_p90": "research_adapter_proxy",
            },
            "measured_profile_complete": True,
            "board_bucket": "futures",
            "symbol": underlying,
        }

    def _compile_strategy_blueprint_safe(self, candidate: dict[str, Any], market_frame: pd.DataFrame) -> dict[str, Any]:
        compile_strategy = self.providers.strategy_dsl_compiler or compile_strategy_blueprint
        compiled = compile_strategy(candidate, market_frame=market_frame, tune_for_factory=True)
        return dict(compiled or {})

    def _build_evidence_chain(
        self,
        *,
        family: str,
        summary: dict[str, Any],
        regime_panel: dict[str, Any],
    ) -> dict[str, Any]:
        evidence_items = [
            {
                "evidence_id": f"{family}_memo",
                "source_type": "local_research_memo",
                "direction": "supportive",
                "summary": "本地研究备忘强调 SC 远月 carry 与近端升贴水切换特征，支持趋势 + 跨月套利双族。",
                "source_path": str(self.memo_path),
            },
            {
                "evidence_id": f"{family}_roll_rule",
                "source_type": "data_definition",
                "direction": "supportive",
                "summary": "本地数据说明明确到期换月与交割保护口径，适合作为常数期限研究适配器的 roll 规则。",
                "source_path": str(self.notes_path),
            },
            {
                "evidence_id": f"{family}_backtest",
                "source_type": "full_sample_backtest",
                "direction": "supportive",
                "summary": (
                    f"全样本后成本年化 {summary['annualized_return']:.2%}，"
                    f"post-cost Sharpe {summary['post_cost_sharpe']:.2f}，"
                    f"最大回撤 {summary['max_drawdown']:.2%}。"
                ),
            },
            {
                "evidence_id": f"{family}_regime",
                "source_type": "regime_panel",
                "direction": "supportive",
                "summary": (
                    f"backwardation 年化 {regime_panel['backwardation']['annualized_return']:.2%}，"
                    f"contango/flat 年化 {regime_panel['contango_or_flat']['annualized_return']:.2%}。"
                ),
            },
        ]
        return {"evidences": evidence_items}

    @staticmethod
    def _build_confidence_contract(summary: dict[str, Any]) -> dict[str, Any]:
        return {
            "prediction_quality": {
                "support_samples": int(summary.get("trade_count") or 0),
                "historical_hit_rate": round(_safe_float(summary.get("win_rate")), 6),
                "post_cost_sharpe": round(_safe_float(summary.get("post_cost_sharpe")), 6),
                "alpha_decay": round(_safe_float(summary.get("alpha_decay")), 6),
            }
        }

    @staticmethod
    def _build_constraint_check() -> dict[str, Any]:
        return {
            "coverage_ratio": 1.0,
            "intersection_ratio": 1.0,
            "target_overlap_count": 1,
            "constraint_violation": False,
            "alignment_contract_violation": False,
        }

    @staticmethod
    def _trend_dsl(price_column, curve_legs) -> dict[str, Any]:
        return {
            "version": "1.0",
            "timeframe": "daily",
            "entry": {
                "all": [
                    {
                        "op": "gt",
                        "left": {"field": "close"},
                        "right": {"indicator": "sma", "field": "close", "window": 20},
                        "trade_plan_node_id": "entry_trend_1",
                    },
                    {
                        "op": "gt",
                        "left": {"indicator": "sma", "field": "close", "window": 20},
                        "right": {"indicator": "sma", "field": "close", "window": 60},
                    },
                ]
            },
            "exit": {
                "any": [
                    {
                        "op": "lt",
                        "left": {"field": "close"},
                        "right": {"indicator": "sma", "field": "close", "window": 20},
                        "trade_plan_node_id": "exit_trend_1",
                    },
                    {
                        "op": "lt",
                        "left": {"indicator": "sma", "field": "close", "window": 20},
                        "right": {"indicator": "sma", "field": "close", "window": 60},
                    },
                ]
            },
            "metadata": {
                "signal_reference_series": price_column,
                "trade_leg_definition": deepcopy(curve_legs),
            },
        }

    @staticmethod
    def _spread_dsl(config: SpreadConfig, spread_column, curve_legs) -> dict[str, Any]:
        return {
            "version": "1.0",
            "timeframe": "daily",
            "entry": {
                "all": [
                    {
                        "op": "gte",
                        "left": {"indicator": "zscore", "field": "close", "window": 40},
                        "right": {"value": round(config.entry_z_low, 4)},
                        "trade_plan_node_id": "entry_spread_1",
                    },
                    {
                        "op": "lte",
                        "left": {"indicator": "zscore", "field": "close", "window": 40},
                        "right": {"value": round(config.entry_z_high, 4)},
                    }
                ]
            },
            "exit": {
                "any": [
                    {
                        "op": "gt",
                        "left": {"indicator": "zscore", "field": "close", "window": 40},
                        "right": {"value": round(config.exit_z, 4)},
                        "trade_plan_node_id": "exit_spread_1",
                    }
                ]
            },
            "metadata": {
                "signal_reference_series": spread_column,
                "trade_leg_definition": deepcopy(curve_legs),
                "mark_to_market_mode": "actual_contract_legs",
                "entry_z_band": {
                    "low": round(config.entry_z_low, 4),
                    "high": round(config.entry_z_high, 4),
                },
            },
        }

    def _trend_draft(self, config: TrendConfig, execution_profile: ExecutionProfile, backtest: dict) -> _CandidateDraft:
        leg_month = int(config.leg_month)
        strategy_name = f"SC Trend Carry M{leg_month}"
        signal_series = backtest["signal_series"]
        price_column = f"price_{leg_month:02d}"
        curve_legs = [{"side": "long", "leg_type": "month_offset", "month": leg_month}]
        instrument_profile = self._instrument_profile_from_series(
            series=signal_series,
            underlying="SC",
            curve_legs=curve_legs,
            roll_rule={
                "rule_type": "constant_maturity_roll",
                "exit_before_front_delivery_days": 3,
                "front_contract_column": "contract_01",
            },
        )
        raw_dsl = self._trend_dsl(price_column, curve_legs)
        trade_plan = {
            "entry": {
                "node_id": "entry_trend_1",
                "claim_ids": ["claim_trend_1"],
                "entry_bias": "carry_trend_follow",
            },
            "exit": {
                "node_id": "exit_trend_1",
                "claim_ids": ["claim_trend_1"],
                "exit_bias": "trend_decay_or_delivery_protection",
            },
            "steps": [
                {
                    "node_id": "step_trend_hold",
                    "claim_ids": ["claim_trend_1"],
                    "summary": "保持第 3/4 月常数期限多头，roll node 前主动收缩。",
                }
            ],
        }
        prediction_contract = {
            "claims": [
                {
                    "claim_id": "claim_trend_1",
                    "expected_move": "up",
                    "expected_horizon": 15,
                    "evidence_ids": ["trend_memo", "trend_backtest", "trend_regime"],
                    "failure_condition": "near_month_extreme_premium_or_trend_break",
                }
            ]
        }
        portfolio_spec = {
            "position_assumption": "single_futures_directional",
            "target_weight_scheme": "single_contract_margin_budget",
            "max_position_pct": round(execution_profile.margin_budget_fraction, 4),
            "position_sizing_rationale": "用 gross margin 约束远月方向仓位，不假设跨腿保证金优惠。",
        }
        position_sizing = {
            "mode": "margin_budget",
            "position_assumption": "single_futures_directional",
            "margin_budget_fraction": round(execution_profile.margin_budget_fraction, 4),
        }
        holding_horizon = {
            "min_days": 5,
            "max_days": 25,
            "rebalance_interval_days": 1,
            "cooldown_window_days": 2,
            "expected_turnover_band": "medium",
        }
        risk_rules = {
            "stop_loss_pct": round(config.stop_loss_pct, 4),
            "time_stop_days": 25,
            "delivery_protection_days": 3,
            "near_month_premium_floor": round(config.exit_premium_floor, 4),
        }
        rebalance_rule = {
            "mode": "roll_or_signal",
            "frequency_days": 1,
            "roll_guard_days": 3,
        }
        hypothesis_text = "Backwardation carry 与远月趋势延续在近端未出现异常升水时可共振放大。"
        return _CandidateDraft(
            strategy_name=strategy_name,
            signal_series=signal_series,
            instrument_profile=instrument_profile,
            raw_dsl=raw_dsl,
            trade_plan=trade_plan,
            prediction_contract=prediction_contract,
            portfolio_spec=portfolio_spec,
            position_sizing=position_sizing,
            holding_horizon=holding_horizon,
            risk_rules=risk_rules,
            rebalance_rule=rebalance_rule,
            hypothesis_text=hypothesis_text,
        )

    def _spread_draft(self, config: SpreadConfig, execution_profile: ExecutionProfile, backtest: dict) -> _CandidateDraft:
        spread_column, near_price_column, far_price_column = self._spread_definition(config)
        strategy_name = f"SC Spread {config.leg_name.replace('_', '-')}"
        signal_series = backtest["signal_series"]
        near_month = _safe_int(near_price_column.split("_")[1], 1)
        far_month = _safe_int(far_price_column.split("_")[1], near_month + 1)
        curve_legs = [
            {"side": "long", "leg_type": "month_offset", "month": near_month},
            {"side": "short", "leg_type": "month_offset", "month": far_month},
        ]
        instrument_profile = self._instrument_profile_from_series(
            series=signal_series,
            underlying="SC",
            curve_legs=curve_legs,
            roll_rule={
                "rule_type": "calendar_spread_roll",
                "exit_before_front_delivery_days": 3,
                "front_contract_column": "contract_01",
            },
        )
        raw_dsl = self._spread_dsl(config, spread_column, curve_legs)
        trade_plan = {
            "entry": {
                "node_id": "entry_spread_1",
                "claim_ids": ["claim_spread_1"],
                "entry_bias": "buy_near_sell_far_on_pullback",
            },
            "exit": {
                "node_id": "exit_spread_1",
                "claim_ids": ["claim_spread_1"],
                "exit_bias": "mean_reversion_or_delivery_protection",
            },
            "steps": [
                {
                    "node_id": "step_spread_hold",
                    "claim_ids": ["claim_spread_1"],
                    "summary": "维持买近抛远对冲，温和 pullback 后等待价差修复，时间止盈或交割保护离场。",
                }
            ],
        }
        prediction_contract = {
            "claims": [
                {
                    "claim_id": "claim_spread_1",
                    "expected_move": "spread_widen",
                    "expected_horizon": int(config.max_holding_days),
                    "evidence_ids": ["spread_memo", "spread_backtest", "spread_regime"],
                    "failure_condition": "term_structure_reversal_or_delivery_pressure",
                }
            ]
        }
        portfolio_spec = {
            "position_assumption": "paired_futures_spread",
            "target_weight_scheme": "paired_margin_budget",
            "max_position_pct": round(execution_profile.margin_budget_fraction, 4),
            "position_sizing_rationale": "spread gross margin 保守计提，容量受 far-month haircut 限制。",
        }
        position_sizing = {
            "mode": "paired_margin_budget",
            "position_assumption": "paired_futures_spread",
            "margin_budget_fraction": round(execution_profile.margin_budget_fraction, 4),
        }
        holding_horizon = {
            "min_days": 3,
            "max_days": int(config.max_holding_days),
            "rebalance_interval_days": 1,
            "cooldown_window_days": 1,
            "expected_turnover_band": "medium",
        }
        risk_rules = {
            "stop_loss_abs_move": round(abs(config.stop_move), 4),
            "time_stop_days": int(config.max_holding_days),
            "delivery_protection_days": 3,
            "near_month_premium_floor": round(config.exit_premium_floor, 4),
        }
        rebalance_rule = {
            "mode": "signal_or_roll",
            "frequency_days": 1,
            "roll_guard_days": 3,
        }
        hypothesis_text = (
            "SC 期限结构在 backwardation 主导阶段具备稳定 carry，"
            "温和 pullback 后的 2-4/3-4 远端跨月更适合买近抛远并持有到结构修复。"
        )
        return _CandidateDraft(
            strategy_name=strategy_name,
            signal_series=signal_series,
            instrument_profile=instrument_profile,
            raw_dsl=raw_dsl,
            trade_plan=trade_plan,
            prediction_contract=prediction_contract,
            portfolio_spec=portfolio_spec,
            position_sizing=position_sizing,
            holding_horizon=holding_horizon,
            risk_rules=risk_rules,
            rebalance_rule=rebalance_rule,
            hypothesis_text=hypothesis_text,
        )

    @staticmethod
    def _research_assumptions(family, execution_profile):
        research_task = {
            "task_id": "sc_calendar_full_sample_20180726_20250219",
            "task_source": "snapshot",
            "opportunity_type": f"sc_{family}_calendar",
            "target_symbols": ["SC"],
            "preferred_strategy_types": ["dsl_rule", "open_dsl"],
            "allowed_strategy_types": ["dsl_rule", "open_dsl"],
            "validation_focus": "candidate_target_only",
            "objective_profile": "high_precision",
            "trade_density_preference": "low",
            "regime_required": True,
            "cost_robust_required": True,
        }
        execution_assumptions = {
            "initial_capital": 1_000_000,
            "commission_rate": round(execution_profile.commission_rate, 6),
            "slippage_bps": round(execution_profile.slippage_bps, 4),
            "slippage_model": "fixed_plus_capacity_scaled",
            "market_impact_bps": round(execution_profile.market_impact_bps, 4),
            "tradability_filter": True,
            "capacity_participation_rate": round(execution_profile.capacity_participation_rate, 4),
            "margin_rate": round(execution_profile.margin_rate, 4),
            "contract_multiplier": int(execution_profile.contract_multiplier),
            "liquidity_bucket": execution_profile.liquidity_bucket,
            "max_contracts_per_rebalance": int(execution_profile.max_contracts_per_rebalance),
            "market_ruleset": execution_profile.market_ruleset,
            "sell_tax_rate": 0.0,
            "min_trade_lot": 1,
            "t_plus_one": False,
        }
        return research_task, execution_assumptions

    @staticmethod
    def _hypothesis_artifact(
        draft: _CandidateDraft, family, execution_assumptions, capacity_panel, execution_profile, regime_panel,
    ) -> dict[str, Any]:
        return {
            "alpha_hypothesis": draft.hypothesis_text,
            "failure_mode": {
                "primary_failure_mode": "delivery_or_structure_reversal",
                "stop_rule": deepcopy(draft.risk_rules),
            },
            "target_universe_hypothesis": {
                "target_symbols": ["SC"],
                "target_symbol_policy": "prefer_intersection",
                "selection_mode": "explicit",
            },
            "family_hint": family,
            "holding_rationale": (
                "SC 远月方向单边依赖 backwardation carry + 趋势延续。"
                if family == "trend"
                else "买近抛远跨月对冲依赖 spread pullback 后的期限结构修复。"
            ),
            "alpha_half_life": 12 if family == "trend" else 8,
            "cost_sensitivity_grid": {
                "base_case": {
                    "commission_rate": execution_assumptions["commission_rate"],
                    "slippage_bps": execution_assumptions["slippage_bps"],
                    "market_impact_bps": execution_assumptions["market_impact_bps"],
                    "capacity_participation_rate": execution_assumptions["capacity_participation_rate"],
                },
                "stress_case": {
                    "commission_rate": round(execution_assumptions["commission_rate"] * 1.5, 6),
                    "slippage_bps": round(execution_assumptions["slippage_bps"] * 1.5, 4),
                    "market_impact_bps": round(execution_assumptions["market_impact_bps"] * 1.75, 4),
                    "capacity_participation_rate": round(execution_assumptions["capacity_participation_rate"] * 0.75, 4),
                },
            },
            "position_model": draft.portfolio_spec["position_assumption"],
            "capacity_assumption": {
                "capital_buckets": deepcopy(capacity_panel),
                "liquidity_reference_contracts": execution_profile.liquidity_reference_contracts,
                "far_month_liquidity_haircut": execution_profile.far_month_liquidity_haircut,
            },
            "objective_profile": "high_precision",
            "trade_density_preference": "low",
            "entry_selectivity": "strict" if family == "trend" else "narrow",
            "regime_required": True,
            "cost_robust_required": True,
            "market_regime_assumption": {
                "preferred_regime": "backwardation",
                "avoid_regime": "extreme_near_month_premium",
                "regime_panel": deepcopy(regime_panel),
            },
            "validation_focus": "candidate_target_only",
        }

    def _build_candidate(
        self,
        frame: pd.DataFrame,
        *,
        family: str,
        config: TrendConfig | SpreadConfig,
        execution_profile: ExecutionProfile,
        backtest: dict[str, Any],
        capacity_panel: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        summary = backtest["summary"]
        regime_panel = backtest["regime_panel"]
        if family == "trend":
            draft = self._trend_draft(config, execution_profile, backtest)
        else:
            draft = self._spread_draft(config, execution_profile, backtest)

        evidence_chain = self._build_evidence_chain(
            family=family,
            summary=summary,
            regime_panel=regime_panel,
        )
        constraint_check = self._build_constraint_check()
        research_task, execution_assumptions = self._research_assumptions(family, execution_profile)
        hypothesis_artifact = self._hypothesis_artifact(
            draft, family, execution_assumptions, capacity_panel, execution_profile, regime_panel,
        )
        candidate = {
            "status": "submitted",
            "name": draft.strategy_name,
            "strategy_type": "dsl_rule",
            "generator_mode": "futures_calendar_research_adapter",
            "candidate_family": f"sc_{family}",
            "target_symbols": ["SC"],
            "stock_pool": {
                "selection_mode": "explicit",
                "symbols": ["SC"],
                "rationale": "SC 主任务只使用本地 ai_ready 曲线，目标标的固定为原油 SC。",
            },
            "research_task": research_task,
            "hypothesis": draft.hypothesis_text,
            "hypothesis_artifact": hypothesis_artifact,
            "evidence_chain": evidence_chain,
            "prediction_contract": draft.prediction_contract,
            "confidence_contract": self._build_confidence_contract(summary),
            "holding_horizon": draft.holding_horizon,
            "trade_plan": draft.trade_plan,
            "risk_rules": draft.risk_rules,
            "position_sizing": draft.position_sizing,
            "execution_notes": (
                "保守按 gross margin 与 far-month 流动性折扣约束仓位，交割保护窗口前主动减仓。"
            ),
            "rebalance_rule": draft.rebalance_rule,
            "portfolio_spec": draft.portfolio_spec,
            "execution_assumptions": execution_assumptions,
            "validation_profile": {
                "profile": "trade_rule_validation",
                "validation_focus": "candidate_target_only",
                "primary_validation_layer": "target",
                "objective_profile": "high_precision",
                "trade_density_preference": "low",
                "entry_selectivity": "strict" if family == "trend" else "narrow",
                "regime_required": True,
                "cost_robust_required": True,
            },
            "instrument_profile": draft.instrument_profile,
            "constraint_check": constraint_check,
            "candidate_provenance": {
                "generator_mode": "futures_calendar_research_adapter",
                "source_data_path": str(self.data_path),
                "factory_target_status": "submitted",
            },
            "tags": [
                "futures",
                "calendar_spread" if family == "spread" else "calendar_trend",
                "gate3_candidate",
                "submitted",
            ],
            "dsl": {
                **deepcopy(draft.raw_dsl),
                "metadata": {
                    **deepcopy(draft.raw_dsl.get("metadata") or {}),
                    "target_symbols": ["SC"],
                    "stock_pool": {
                        "selection_mode": "explicit",
                        "symbols": ["SC"],
                    },
                    "portfolio_spec": deepcopy(draft.portfolio_spec),
                    "execution_assumptions": deepcopy(execution_assumptions),
                    "validation_profile": {
                        "profile": "trade_rule_validation",
                        "validation_focus": "candidate_target_only",
                        "primary_validation_layer": "target",
                    },
                    "targeting_policy": {
                        "target_symbol_policy": "prefer_intersection",
                        "universe_expansion_policy": "allow_market_fallback",
                        "validation_focus": "candidate_target_only",
                    },
                    "constraint_check": deepcopy(constraint_check),
                    "instrument_profile": deepcopy(draft.instrument_profile),
                },
            },
        }
        compiled_dsl = self._compile_strategy_blueprint_safe(
            candidate,
            market_frame=_to_ohlcv_projection(draft.signal_series),
        )
        return candidate, draft.raw_dsl, compiled_dsl
