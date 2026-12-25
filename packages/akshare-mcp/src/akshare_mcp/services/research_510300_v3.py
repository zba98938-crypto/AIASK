"""510300 validation defaults and read-only access to archived V3 summaries."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from strategy_factory.api.semantic_contract import build_research_validation_contract

MAIN_SCENARIO_SLIPPAGE_BPS = 5.0
CONTROL_SCENARIO_SLIPPAGE_BPS = 0.0
DEFAULT_END_DATE = "2026-04-10"
DEFAULT_TAKE_PROFIT_GRID = (0.15, 0.20, 0.25, 0.30)
DEFAULT_ROTATION_LOOKBACK_MONTHS = (3, 6, 9)
DEFAULT_ROTATION_TREND_WINDOWS = (100, 150)
DEFAULT_LEVERAGE_GRID = (1.5, 2.0)
FUTURES_FALLBACK_COST = {
    "slippage_bps": 2.0,
    "fixed_fee_per_contract": 20.0,
    "margin_rate": 0.12,
    "contract_multiplier": 300,
}


@dataclass(frozen=True)
class ResearchProtocol:
    end_date: str = DEFAULT_END_DATE
    baseline_slippage_bps: float = MAIN_SCENARIO_SLIPPAGE_BPS
    stress_slippage_bps: float = 10.0
    train_months: int = 60
    test_months: int = 12
    step_months: int = 12
    enable_cash_sleeves: bool = False
    enable_enhancements: bool = False
    schedule_clock: str = "prev_close_signal_next_open_execute_same_close_cash_rebuild"
    baseline_reference: str = ""


def build_default_research_validation_contract(
    protocol: ResearchProtocol | None = None,
) -> dict[str, Any]:
    resolved = protocol or ResearchProtocol()
    return build_research_validation_contract(
        walk_forward_config={
            "train_months": int(resolved.train_months),
            "test_months": int(resolved.test_months),
            "step_months": int(resolved.step_months),
        },
        baseline_reference={
            "name": str(resolved.baseline_reference or "510300_baseline_reference"),
            "end_date": str(resolved.end_date),
            "baseline_slippage_bps": float(resolved.baseline_slippage_bps),
            "stress_slippage_bps": float(resolved.stress_slippage_bps),
        },
        cash_sleeve_policy={
            "enabled": bool(resolved.enable_cash_sleeves),
            "schedule_clock": str(resolved.schedule_clock),
        },
        cost_sensitivity_grid={
            "base_slippage_bps": float(resolved.baseline_slippage_bps),
            "stress_slippage_bps": float(resolved.stress_slippage_bps),
            "main_scenario_slippage_bps": float(MAIN_SCENARIO_SLIPPAGE_BPS),
            "control_scenario_slippage_bps": float(CONTROL_SCENARIO_SLIPPAGE_BPS),
        },
        capacity_execution={
            "futures_fallback_cost": dict(FUTURES_FALLBACK_COST),
            "schedule_clock": str(resolved.schedule_clock),
        },
        multiple_testing={
            "mode": "formal_runtime",
            "white_reality_check_enabled": True,
            "hansen_spa_enabled": True,
            "pbo_enabled": True,
        },
        admission_thresholds={
            "validation_profile": {
                "profile": "trade_rule_validation",
                "validation_focus": "target_plus_representative",
                "primary_validation_layer": "target",
            },
            "business_admission_gate": {
                "benchmark_return_multiple_min": 2.0,
                "benchmark_drawdown_mode": "lte",
                "cost_sensitivity_required_bps": [0.0, 5.0, 10.0],
                "cash_sleeve_required": True,
            },
            "take_profit_grid": list(DEFAULT_TAKE_PROFIT_GRID),
            "rotation_lookback_months": list(DEFAULT_ROTATION_LOOKBACK_MONTHS),
            "rotation_trend_windows": list(DEFAULT_ROTATION_TREND_WINDOWS),
            "leverage_grid": list(DEFAULT_LEVERAGE_GRID),
        },
        family_holding_bucket={
            "family": "510300_default",
            "holding_bucket": "medium",
            "enable_enhancements": bool(resolved.enable_enhancements),
        },
        field_provenance={
            "walk_forward_config": "derived",
            "baseline_reference": "derived",
            "cash_sleeve_policy": "derived",
            "cost_sensitivity_grid": "derived",
            "capacity_execution": "derived",
            "multiple_testing": "derived",
            "admission_thresholds": "derived",
            "family_holding_bucket": "derived",
        },
    )


def load_bundle_summary(bundle_dir: Path) -> dict[str, Any]:
    return json.loads((bundle_dir / "summary.json").read_text(encoding="utf-8"))


def required_summary_fields() -> set[str]:
    return {
        "research_protocol",
        "instrument_resolution",
        "cost_scenarios",
        "oos_folds",
        "cash_sleeve_results",
        "enhancement_results",
        "selection_gate",
        "final_recommendation",
    }
