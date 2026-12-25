"""参数网格、排序与容量压力评估。"""
from __future__ import annotations

import math
import pandas as pd
from typing import Any

from .metrics import _safe_float, _safe_int
from .models import CAPITAL_BUCKETS, ExecutionProfile, SpreadConfig, TrendConfig
from .simulation import CalendarSimulation


class CalendarEvaluation(CalendarSimulation):
    def _run_trend_grid(self, frame: pd.DataFrame, *, capital: float) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for leg_month in (3, 4):
            for carry_threshold in (0.0, 0.5, 1.0):
                for volatility_cap in (0.03, 0.04, 0.05, 0.06):
                    for price_to_ma60_cap in (1.08, 1.12, 1.20):
                        for stop_loss_pct in (0.05, 0.07):
                            config = TrendConfig(
                                leg_month=leg_month,
                                carry_threshold=carry_threshold,
                                volatility_cap=volatility_cap,
                                price_to_ma60_cap=price_to_ma60_cap,
                                stop_loss_pct=stop_loss_pct,
                            )
                            execution_profile = self._trend_execution_profile(config)
                            backtest = self._simulate_trend(
                                frame,
                                config,
                                capital=capital,
                                execution_profile=execution_profile,
                            )
                            results.append(
                                {
                                    "config": config,
                                    "execution_profile": execution_profile,
                                    "backtest": backtest,
                                }
                            )
        return results
    def _run_spread_grid(self, frame: pd.DataFrame, *, capital: float) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for leg_name in ("1_2", "2_3", "3_4", "1_3", "2_4"):
            for entry_z_low, entry_z_high in (
                (-1.0, 0.0),
                (-0.75, 0.25),
                (-0.5, 0.5),
                (-0.25, 0.75),
            ):
                for exit_z in (0.75, 1.0, 1.25):
                    for stop_move in (-3.0, -5.0):
                        for slope_floor in (0.0, 0.5):
                            for max_holding_days in (30, 45):
                                for require_price_trend in (True, False):
                                    config = SpreadConfig(
                                        leg_name=leg_name,
                                        entry_z_low=entry_z_low,
                                        entry_z_high=entry_z_high,
                                        exit_z=exit_z,
                                        stop_move=stop_move,
                                        slope_floor=slope_floor,
                                        max_holding_days=max_holding_days,
                                        require_price_trend=require_price_trend,
                                    )
                                    execution_profile = self._spread_execution_profile(config)
                                    backtest = self._simulate_spread(
                                        frame,
                                        config,
                                        capital=capital,
                                        execution_profile=execution_profile,
                                    )
                                    results.append(
                                        {
                                            "config": config,
                                            "execution_profile": execution_profile,
                                            "backtest": backtest,
                                        }
                                    )
        return results

    @staticmethod
    def _rank_results(raw_results: list[dict[str, Any]], *, minimum_annualized_return: float = 0.10) -> list[dict[str, Any]]:
        filtered = [
            item for item in raw_results
            if _safe_float(item["backtest"]["summary"].get("annualized_return")) >= minimum_annualized_return
            and _safe_int(item["backtest"]["summary"].get("trade_count")) >= 6
        ]
        if not filtered:
            fallback_pool = [
                item for item in raw_results
                if _safe_int(item["backtest"]["summary"].get("trade_count")) >= 3
            ] or list(raw_results)
            return sorted(
                fallback_pool,
                key=lambda item: (
                    _safe_float(item["backtest"]["summary"].get("annualized_return")),
                    _safe_float(item["backtest"]["summary"].get("post_cost_sharpe")),
                    _safe_float(item["backtest"]["summary"].get("win_rate")),
                    -abs(_safe_float(item["backtest"]["summary"].get("max_drawdown"))),
                    _safe_int(item["backtest"]["summary"].get("trade_count")),
                ),
                reverse=True,
            )
        return sorted(
            filtered,
            key=lambda item: (
                _safe_float(item["backtest"]["summary"].get("post_cost_sharpe")),
                _safe_float(item["backtest"]["summary"].get("annualized_return")),
                _safe_float(item["backtest"]["summary"].get("win_rate")),
                -abs(_safe_float(item["backtest"]["summary"].get("max_drawdown"))),
                _safe_int(item["backtest"]["summary"].get("trade_count")),
            ),
            reverse=True,
        )

    def _stress_test(
        self,
        frame: pd.DataFrame,
        *,
        family: str,
        config: TrendConfig | SpreadConfig,
        execution_profile: ExecutionProfile,
    ) -> list[dict[str, Any]]:
        panel: list[dict[str, Any]] = []
        simulator = self._simulate_trend if family == "trend" else self._simulate_spread
        for capital in CAPITAL_BUCKETS:
            backtest = simulator(
                frame,
                config,
                capital=float(capital),
                execution_profile=execution_profile,
            )
            if family == "trend":
                price_column = f"price_{config.leg_month:02d}"
                stress_reference = float(frame[price_column].median() or frame["price_01"].median())
                leg_multiplier = 1
            else:
                spread_column, near_price_column, far_price_column = self._spread_definition(config)
                stress_reference = float(
                    frame[near_price_column].add(frame[far_price_column]).median()
                    or frame["price_01"].median()
                )
                leg_multiplier = 2
            gross_margin_per_contract = (
                stress_reference
                * execution_profile.contract_multiplier
                * execution_profile.margin_rate
                * leg_multiplier
            )
            margin_cap = math.floor(capital * execution_profile.margin_budget_fraction / max(gross_margin_per_contract, 1.0))
            participation_cap = math.floor(
                execution_profile.liquidity_reference_contracts
                * execution_profile.capacity_participation_rate
                * execution_profile.far_month_liquidity_haircut
            )
            if family == "trend":
                stress_loss_per_contract = max(stress_reference * 0.06 * execution_profile.contract_multiplier, 1.0)
            else:
                stress_loss_per_contract = max(4.0 * execution_profile.contract_multiplier, 1.0)
            drawdown_cap = self._drawdown_cap(
                capital=capital,
                execution_profile=execution_profile,
                stress_loss_per_contract=stress_loss_per_contract,
            )
            actual_contract_cap = max(
                1,
                min(
                    margin_cap,
                    participation_cap,
                    execution_profile.max_contracts_per_rebalance,
                    drawdown_cap,
                ),
            )
            constraint_map = {
                "participation": participation_cap,
                "margin": margin_cap,
                "max_contracts": execution_profile.max_contracts_per_rebalance,
                "drawdown": drawdown_cap,
            }
            binding_constraint = min(constraint_map, key=lambda key: constraint_map[key])
            summary = backtest["summary"]
            panel.append(
                {
                    "capital": int(capital),
                    "annualized_return": round(_safe_float(summary.get("annualized_return")), 6),
                    "post_cost_sharpe": round(_safe_float(summary.get("post_cost_sharpe")), 6),
                    "max_drawdown": round(_safe_float(summary.get("max_drawdown")), 6),
                    "win_rate": round(_safe_float(summary.get("win_rate")), 6),
                    "trade_count": int(summary.get("trade_count") or 0),
                    "capacity_limit_contracts": int(actual_contract_cap),
                    "binding_constraint": binding_constraint,
                    "participation_cap": int(participation_cap),
                    "margin_cap": int(margin_cap),
                    "max_contracts_cap": int(execution_profile.max_contracts_per_rebalance),
                    "drawdown_cap": int(drawdown_cap),
                }
            )
        return panel
