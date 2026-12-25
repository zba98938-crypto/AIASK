"""SC 研究输入规格、执行约束及结果结构。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from aiask_quant_core.runtime_paths import project_path, runtime_path


def _resolve_sc_pack_artifact(pattern: str, fallback: str) -> Path:
    matches = sorted(DEFAULT_SC_PACK_DIR.glob(pattern))
    if matches:
        return matches[0]
    return DEFAULT_SC_PACK_DIR / fallback


DEFAULT_SC_PACK_DIR = project_path("docs/原油/ai_ready")
DEFAULT_SC_DATA_PATH = _resolve_sc_pack_artifact(
    "tables/timeseries/dataset_*_sc_spread_timeseries_all_daily.csv",
    "tables/timeseries/dataset_18_sc_spread_timeseries_all_daily.csv",
)
DEFAULT_SC_MEMO_PATH = _resolve_sc_pack_artifact(
    "strategy_notes/doc_*_crude_oil_strategy_memo.md",
    "strategy_notes/doc_05_crude_oil_strategy_memo.md",
)
DEFAULT_SC_NOTES_PATH = _resolve_sc_pack_artifact(
    "strategy_notes/doc_*_sc_spread_data_notes.md",
    "strategy_notes/doc_07_sc_spread_data_notes.md",
)
DEFAULT_OUTPUT_DIR = runtime_path("reports", "sc_calendar_research")
CAPITAL_BUCKETS = (1_000_000.0, 5_000_000.0, 10_000_000.0, 30_000_000.0, 100_000_000.0)
GENERALIZATION_UNDERLYINGS = (
    ("I", "铁矿石"),
    ("EC", "集运"),
    ("CU", "沪铜"),
    ("AL", "沪铝"),
    ("ZN", "沪锌"),
    ("NI", "沪镍"),
)
_EMPTY_VALUES = (None, "", [], {})


@dataclass(frozen=True)
class ExecutionProfile:
    commission_rate: float
    slippage_bps: float
    market_impact_bps: float
    margin_rate: float
    contract_multiplier: int
    capacity_participation_rate: float
    liquidity_bucket: str
    max_contracts_per_rebalance: int
    liquidity_reference_contracts: int
    far_month_liquidity_haircut: float
    margin_budget_fraction: float
    drawdown_budget_fraction: float
    market_ruleset: str = "cn_futures"


@dataclass(frozen=True)
class TrendConfig:
    leg_month: int
    carry_threshold: float
    volatility_cap: float
    price_to_ma60_cap: float
    stop_loss_pct: float
    near_premium_floor: float = -2.0
    exit_premium_floor: float = -3.0
    ma_fast_window: int = 20
    ma_slow_window: int = 60
    slope_window: int = 10

    @property
    def family_name(self) -> str:
        return "trend"

    @property
    def strategy_code(self) -> str:
        carry_token = str(self.carry_threshold).replace(".", "p")
        vol_token = str(self.volatility_cap).replace(".", "p")
        stop_token = str(self.stop_loss_pct).replace(".", "p")
        return f"trend_m{self.leg_month}_carry{carry_token}_vol{vol_token}_stop{stop_token}"


@dataclass(frozen=True)
class SpreadConfig:
    leg_name: str
    entry_z_low: float
    entry_z_high: float
    exit_z: float
    stop_move: float
    slope_floor: float
    max_holding_days: int = 40
    require_price_trend: bool = True
    z_window: int = 40
    near_premium_floor: float = -2.0
    exit_premium_floor: float = -3.0

    @property
    def family_name(self) -> str:
        return "spread"

    @property
    def strategy_code(self) -> str:
        entry_low_token = str(self.entry_z_low).replace(".", "p").replace("-", "n")
        entry_high_token = str(self.entry_z_high).replace(".", "p").replace("-", "n")
        exit_token = str(self.exit_z).replace(".", "p").replace("-", "n")
        stop_token = str(abs(self.stop_move)).replace(".", "p")
        hold_token = str(int(self.max_holding_days))
        trend_token = "trend" if self.require_price_trend else "carry"
        return (
            f"spread_{self.leg_name}_band{entry_low_token}_to_{entry_high_token}"
            f"_exit{exit_token}_stop{stop_token}_hold{hold_token}_{trend_token}"
        )


@dataclass(frozen=True)
class StrategyResult:
    family: str
    strategy_code: str
    name: str
    config: dict[str, Any]
    execution_profile: dict[str, Any]
    summary: dict[str, Any]
    regime_panel: dict[str, Any]
    capacity_panel: list[dict[str, Any]]
    trades: list[dict[str, Any]]
    candidate: dict[str, Any]
    raw_dsl: dict[str, Any]
    compiled_dsl: dict[str, Any]
