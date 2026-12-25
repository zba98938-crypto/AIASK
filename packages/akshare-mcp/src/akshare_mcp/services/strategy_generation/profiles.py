"""主题偏好和生成任务约束。"""
from __future__ import annotations

import logging
from typing import Any, Optional

from .definitions import _THEME_LOOKUP
from .market_fallbacks import _sector_item_name

logger = logging.getLogger(__name__)


def _is_defensive_theme(theme_code: str) -> bool:
    """判断主题是否属于防御/价值类（适合均值回归而非趋势跟踪）。"""
    theme_info = _THEME_LOOKUP.get(theme_code, {})
    parent = theme_info.get("parent", "")
    if parent in ("defensive",):
        return True
    if theme_code in ("high_dividend_banks", "insurance_pension"):
        return True
    return False


def _fear_greed_score(snapshot: dict[str, Any]) -> int:
    raw = snapshot.get("fear_greed_index")
    if raw is None:
        raw = dict(snapshot.get("fear_greed") or {}).get("score")
    try:
        return int(float(raw or 50))
    except (TypeError, ValueError):
        return 50


def _north_fund_inflow(snapshot: dict[str, Any]) -> float:
    north_fund = dict(snapshot.get("north_fund") or {})
    for key in ("net_inflow", "net_inflow_amount", "amount", "inflow"):
        value = north_fund.get(key)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError) as _swallowed:
            logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            continue
    return 0.0


def _theme_parent(theme_code: str) -> str:
    return str(_THEME_LOOKUP.get(theme_code, {}).get("parent") or "").strip()


def _is_growth_theme(theme_code: str) -> bool:
    parent = _theme_parent(theme_code)
    if parent in {"technology", "new_energy", "defense"}:
        return True
    return theme_code in {
        "chip_domestic",
        "new_energy_vehicle",
        "photovoltaic_wind",
        "telecom_5g",
        "software_saas",
        "robotics_automation",
        "data_center_cloud",
    }


def _is_rotation_theme(theme_code: str) -> bool:
    parent = _theme_parent(theme_code)
    if parent in {"commodities", "policy", "infrastructure", "global_trade", "real_estate"}:
        return True
    return theme_code in {
        "upstream_oil_gas",
        "shipping_trade",
        "real_estate_chain",
        "rare_earth_metals",
        "infrastructure",
        "carbon_neutral",
    }


def _is_flow_preferred_theme(theme_code: str) -> bool:
    parent = _theme_parent(theme_code)
    if parent in {"consumer", "defensive", "technology", "new_energy"}:
        return True
    return theme_code in {
        "liquor_consumption",
        "high_dividend_banks",
        "insurance_pension",
        "chip_domestic",
        "software_saas",
        "data_center_cloud",
    }


def _theme_hot_sector_strength(theme_code: str, snapshot: dict[str, Any], input_data: Optional[dict[str, Any]] = None) -> float:
    theme_info = _THEME_LOOKUP.get(theme_code, {})
    aliases = {
        str(alias or "").strip().lower()
        for alias in list(theme_info.get("aliases") or [])
        if str(alias or "").strip()
    }
    aliases.add(str(theme_info.get("name") or theme_code).strip().lower())
    max_change = 0.0
    for sector_item in list((snapshot.get("hot_sectors") or (input_data or {}).get("market_snapshot", {}).get("sectors")) or []):
        name = _sector_item_name(sector_item).lower()
        if not name:
            continue
        if not any(alias and (alias in name or name in alias) for alias in aliases):
            continue
        try:
            max_change = max(max_change, abs(float((sector_item or {}).get("change_pct") or 0.0)))
        except (AttributeError, TypeError, ValueError):
            max_change = max(max_change, 0.0)
    return max_change


def _collapsed_hint_text(value: Any) -> str:
    return (
        str(value or "")
        .strip()
        .lower()
        .replace(" ", "")
        .replace("_", "")
        .replace("-", "")
    )


def _snapshot_strategy_generation_profile(research_task: Optional[dict[str, Any]]) -> dict[str, Any]:
    task = dict(research_task or {})
    task_source = str(task.get("task_source") or "").strip().lower()
    opportunity_type = str(task.get("opportunity_type") or "").strip().lower()
    validation_focus = str(task.get("validation_focus") or "").strip().lower()
    allowed_strategy_types = [
        str(item).strip()
        for item in list(task.get("allowed_strategy_types") or [])
        if str(item).strip()
    ]
    template_profile = str(task.get("template_generation_profile") or "").strip().lower()
    hint_blob = " ".join(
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
    collapsed = _collapsed_hint_text(hint_blob)
    conservative_snapshot_task = (
        task_source == "snapshot"
        and (
            opportunity_type in {"candidate_family_activation", "candidate_factor_activation", "factor_acceleration"}
            or validation_focus == "candidate_target_only"
            or template_profile.startswith("conservative_")
        )
    )
    mean_reversion_tokens = (
        "closelocation",
        "intradayresilience",
        "trendefficiency",
        "pullback",
        "quality",
        "stability",
        "quiet",
        "resilience",
        "repair",
        "reversion",
        "defensive",
        "rsi",
    )
    flow_tokens = (
        "capitalflow",
        "northcapital",
        "northbound",
        "fundflow",
        "liquidity",
        "turnover",
    )
    rotation_tokens = (
        "rotation",
        "sector",
        "cycle",
        "divergence",
        "breadth",
    )
    breakout_tokens = (
        "momentum",
        "macross",
        "cross",
        "trend",
        "breakout",
        "gapcontinuation",
        "expansion",
        "acceleration",
        "volatility",
    )
    if not template_profile:
        if any(token in collapsed for token in mean_reversion_tokens):
            template_profile = "conservative_mean_reversion"
        elif any(token in collapsed for token in flow_tokens):
            template_profile = "conservative_flow"
        elif any(token in collapsed for token in rotation_tokens):
            template_profile = "conservative_rotation"
        elif any(token in collapsed for token in breakout_tokens):
            template_profile = "conservative_breakout"
        elif conservative_snapshot_task:
            template_profile = "conservative_trend"

    disable_momentum = (
        conservative_snapshot_task
        and (
            "momentum" not in allowed_strategy_types
            or template_profile in {
                "conservative_mean_reversion",
                "conservative_flow",
                "conservative_rotation",
                "conservative_trend",
                "conservative_breakout",
            }
        )
    )
    candidate_cap = 4
    if conservative_snapshot_task:
        candidate_cap = 1 if opportunity_type in {"candidate_family_activation", "candidate_factor_activation"} else 2

    return {
        "task_source": task_source,
        "opportunity_type": opportunity_type,
        "validation_focus": validation_focus,
        "allowed_strategy_types": allowed_strategy_types,
        "template_generation_profile": template_profile,
        "conservative_snapshot_task": conservative_snapshot_task,
        "disable_momentum": disable_momentum,
        "candidate_cap": candidate_cap,
    }
