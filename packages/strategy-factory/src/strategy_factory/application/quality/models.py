"""门禁结果、配额与取样策略常量。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

from ..runtime import get_strategy_factory_package as _runtime_get_strategy_factory_package


_PRE_GATE_SIGNAL_DENSITY_MIN = 4.0
_PRE_GATE_SIGNAL_DENSITY_MAX = 100.0
_PRE_GATE_FAMILY_QUOTA_DEFAULT = 8
_PRE_GATE_PER_STOCK_QUOTA_DEFAULT = 5
_GATE_0_BATCH_SIZE = 100
_SNAPSHOT_ALIGNMENT_HARD_BLOCK_COVERAGE = 0.05
_SNAPSHOT_ALIGNMENT_HARD_BLOCK_INTERSECTION = 0.05
_SNAPSHOT_ALIGNMENT_SOFT_COVERAGE = 0.35
_SNAPSHOT_ALIGNMENT_SOFT_INTERSECTION = 0.25
_SNAPSHOT_HIGH_TURNOVER_THRESHOLD = 1.25
_SNAPSHOT_VERY_HIGH_TURNOVER_THRESHOLD = 1.75
_SNAPSHOT_LOW_EDGE_BUFFER = 0.12
_PIPELINE_MA_CROSS_GATE1_REPRESENTATIVE_FLOOR = 5
_PIPELINE_RSI_GATE1_REPRESENTATIVE_FLOOR = 4
_PIPELINE_RSI_ALIGNMENT_HARD_BLOCK_INTERSECTION = 0.5
_PIPELINE_MA_CROSS_HIGH_TURNOVER_THRESHOLD = 1.5
_PIPELINE_MA_CROSS_VERY_HIGH_TURNOVER_THRESHOLD = 2.0
_PIPELINE_MA_CROSS_EDGE_RETURN_FLOOR = 0.01
_RL_BANDIT_ALIGNMENT_HARD_BLOCK_COVERAGE = 0.3
_RL_BANDIT_ALIGNMENT_HARD_BLOCK_INTERSECTION = 0.45
_RL_BANDIT_ALIGNMENT_SOFT_COVERAGE = 0.4
_RL_BANDIT_ALIGNMENT_SOFT_INTERSECTION = 0.5
_RL_BANDIT_VOLATILITY_BREAKOUT_ALIGNMENT_HARD_BLOCK_INTERSECTION = 0.15
_RL_BANDIT_VOLATILITY_BREAKOUT_ALIGNMENT_MIN_TARGET_COUNT = 10
_PRE_GATE_MARKET_CAP_THRESHOLDS = {
    "high": 20_000_000_000.0,
    "medium": 8_000_000_000.0,
    "low": 2_000_000_000.0,
    "all": 0.0,
}
_PRE_GATE_TURNOVER_THRESHOLDS = {
    "high": 1_500_000_000.0,
    "medium": 300_000_000.0,
    "low": 50_000_000.0,
    "all": 0.0,
}

def _compat_setting(name: str, default):
    return default


def get_strategy_factory_package():
    return _runtime_get_strategy_factory_package()


@dataclass
class GateResult:
    """单个门禁的结果。"""
    passed: bool
    gate: str
    reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)
