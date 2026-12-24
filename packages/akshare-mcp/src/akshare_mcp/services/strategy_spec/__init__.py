"""Strategy specifications, generation inputs and defaults."""

from .constants import (
    DEFAULT_CODES,
    RESEARCH_CANDIDATE_POOL_LIMIT,
    RESEARCH_FINANCIAL_DETAIL_LIMIT,
    RESEARCH_KLINE_SCAN_LIMIT,
    RESEARCH_SYMBOL_DETAIL_LIMIT,
    RESEARCH_UNIVERSE_PAGE_SIZE,
    RESEARCH_UNIVERSE_SCAN_LIMIT,
)
from .defaults import _default_holding_horizon as _default_holding_horizon
from .defaults import _default_position_sizing as _default_position_sizing
from .defaults import _default_rebalance_rule as _default_rebalance_rule
from .defaults import _default_risk_rules as _default_risk_rules
from .defaults import _default_targeting_policy as _default_targeting_policy
from .defaults import _default_trade_plan as _default_trade_plan
from .model import StrategySpec
from .normalizers import _safe_normalize_research_task as _safe_normalize_research_task

__all__ = [
    "DEFAULT_CODES",
    "RESEARCH_CANDIDATE_POOL_LIMIT",
    "RESEARCH_FINANCIAL_DETAIL_LIMIT",
    "RESEARCH_KLINE_SCAN_LIMIT",
    "RESEARCH_SYMBOL_DETAIL_LIMIT",
    "RESEARCH_UNIVERSE_PAGE_SIZE",
    "RESEARCH_UNIVERSE_SCAN_LIMIT",
    "StrategySpec",
]
