"""按市场状态选择本地后备候选。"""
from __future__ import annotations

import logging
from typing import Any

from .definitions import _THEME_LOOKUP
from .market_fallbacks import _snapshot_sector_names
from .profiles import (
    _fear_greed_score,
    _is_defensive_theme,
    _is_flow_preferred_theme,
    _is_growth_theme,
    _is_rotation_theme,
    _north_fund_inflow,
    _snapshot_strategy_generation_profile,
    _theme_hot_sector_strength,
)
from .templates import (
    _build_divergence_templates,
    _build_flow_templates,
    _build_mean_reversion_templates,
    _build_rotation_templates,
    _build_trend_templates,
    _dedupe_candidates,
    _filter_templates_by_allowed_types,
)

logger = logging.getLogger(__name__)


def _conservative_templates(
    theme_name: str,
    theme_code: str,
    symbols: list[str],
    stock_pool: dict[str, Any],
    generation_profile: dict[str, Any],
    *,
    risk_on: bool,
    risk_off: bool,
    hot_strength: float,
    north_inflow: float,
    include_breakout: bool,
    include_gap_fill: bool,
) -> list[dict[str, Any]]:
    templates: list[dict[str, Any]] = []
    template_profile = str(generation_profile.get("template_generation_profile") or "").strip().lower()
    if template_profile == "conservative_mean_reversion":
        templates.extend(
            _build_mean_reversion_templates(
                theme_name,
                theme_code,
                symbols,
                stock_pool,
                include_gap_fill=True,
            )
        )
        if not risk_off:
            templates.extend(_build_rotation_templates(theme_name, theme_code, symbols, stock_pool))
    elif template_profile == "conservative_flow":
        templates.extend(_build_flow_templates(theme_name, theme_code, symbols, stock_pool))
        templates.extend(_build_rotation_templates(theme_name, theme_code, symbols, stock_pool))
        templates.extend(
            _build_trend_templates(
                theme_name,
                theme_code,
                symbols,
                stock_pool,
                conservative=True,
                disable_momentum=True,
            )
        )
    elif template_profile == "conservative_rotation":
        templates.extend(_build_rotation_templates(theme_name, theme_code, symbols, stock_pool))
        templates.extend(_build_divergence_templates(theme_name, theme_code, symbols, stock_pool))
        if risk_on or hot_strength >= 1.0:
            templates.extend(
                _build_trend_templates(
                    theme_name,
                    theme_code,
                    symbols,
                    stock_pool,
                    conservative=True,
                    disable_momentum=True,
                )
            )
    elif template_profile == "conservative_breakout":
        templates.extend(
            _build_trend_templates(
                theme_name,
                theme_code,
                symbols,
                stock_pool,
                include_breakout=include_breakout or hot_strength >= 1.0,
                conservative=True,
                disable_momentum=True,
                prefer_breakout_first=True,
            )
        )
        if north_inflow > 0 and _is_flow_preferred_theme(theme_code):
            templates.extend(_build_flow_templates(theme_name, theme_code, symbols, stock_pool))
    else:
        if risk_off or not _is_growth_theme(theme_code):
            templates.extend(
                _build_mean_reversion_templates(
                    theme_name,
                    theme_code,
                    symbols,
                    stock_pool,
                    include_gap_fill=include_gap_fill,
                )
            )
        templates.extend(_build_rotation_templates(theme_name, theme_code, symbols, stock_pool))
        templates.extend(
            _build_trend_templates(
                theme_name,
                theme_code,
                symbols,
                stock_pool,
                include_breakout=include_breakout and risk_on,
                conservative=True,
                disable_momentum=True,
            )
        )
    return templates


async def _fallback_strategy_generation(db: Any, input_data: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """使用 DSL 模板库生成策略，根据主题类型选择合适的策略模板。"""
    confirmations = list(input_data.get("confirmations") or [])
    confirmed = [c for c in confirmations if c.get("confirmed")]
    if not confirmed:
        confirmed = confirmations[:2]  # 至少生成一些候选

    # 按 theme_code 分组
    theme_symbols: dict[str, list[str]] = {}
    for conf in confirmed:
        tc = str(conf.get("theme_code") or "default").strip()
        sym = str(conf.get("symbol") or "").strip()
        if sym:
            theme_symbols.setdefault(tc, []).append(sym)

    candidates: list[dict[str, Any]] = []
    fear_greed = _fear_greed_score(snapshot)
    north_inflow = _north_fund_inflow(snapshot)
    hot_sector_count = len(_snapshot_sector_names(snapshot, input_data))
    generation_profile = _snapshot_strategy_generation_profile(input_data.get("research_task"))
    risk_on = fear_greed >= 58 or north_inflow > 0 or hot_sector_count >= 3
    risk_off = fear_greed <= 45 or str(snapshot.get("sentiment") or "").strip().lower() in {"fear", "risk_off", "weak"}
    for theme_code, symbols in theme_symbols.items():
        theme_info = _THEME_LOOKUP.get(theme_code, {})
        theme_name = theme_info.get("name", theme_code)
        stock_pool = {"selection_mode": "explicit", "symbols": list(symbols)}
        hot_strength = _theme_hot_sector_strength(theme_code, snapshot, input_data)
        include_breakout = _is_growth_theme(theme_code) and (risk_on or hot_strength >= 1.5)
        include_gap_fill = _is_defensive_theme(theme_code) or risk_off
        templates: list[dict[str, Any]] = []
        if generation_profile.get("conservative_snapshot_task"):
            templates = _conservative_templates(
                theme_name, theme_code, symbols, stock_pool, generation_profile,
                risk_on=risk_on, risk_off=risk_off, hot_strength=hot_strength, north_inflow=north_inflow,
                include_breakout=include_breakout, include_gap_fill=include_gap_fill,
            )
            templates = _filter_templates_by_allowed_types(
                templates,
                list(generation_profile.get("allowed_strategy_types") or []),
            )
            capped_templates = _dedupe_candidates(templates)[: int(generation_profile.get("candidate_cap") or 1)]
            for item in capped_templates:
                item["research_task"] = dict(input_data.get("research_task") or {})
            candidates.extend(capped_templates)
            continue
        if _is_defensive_theme(theme_code):
            templates.extend(
                _build_mean_reversion_templates(
                    theme_name,
                    theme_code,
                    symbols,
                    stock_pool,
                    include_gap_fill=include_gap_fill,
                )
            )
            logger.debug("Fallback: using mean-reversion templates for defensive theme '%s'", theme_code)
        elif _is_rotation_theme(theme_code):
            templates.extend(_build_rotation_templates(theme_name, theme_code, symbols, stock_pool))
            if risk_off:
                templates.extend(
                    _build_mean_reversion_templates(
                        theme_name,
                        theme_code,
                        symbols,
                        stock_pool,
                        include_gap_fill=True,
                    )
                )
            else:
                templates.extend(
                    _build_trend_templates(
                        theme_name,
                        theme_code,
                        symbols,
                        stock_pool,
                        include_breakout=include_breakout or hot_strength >= 1.0,
                    )
                )
        else:
            if risk_off and not _is_growth_theme(theme_code):
                templates.extend(
                    _build_mean_reversion_templates(
                        theme_name,
                        theme_code,
                        symbols,
                        stock_pool,
                        include_gap_fill=include_gap_fill,
                    )
                )
            templates.extend(
                _build_trend_templates(
                    theme_name,
                    theme_code,
                    symbols,
                    stock_pool,
                    include_breakout=include_breakout,
                )
            )

        if hot_sector_count >= 3 and _is_rotation_theme(theme_code):
            templates.extend(_build_rotation_templates(theme_name, theme_code, symbols, stock_pool))
        if north_inflow > 0 and _is_flow_preferred_theme(theme_code):
            templates.extend(_build_flow_templates(theme_name, theme_code, symbols, stock_pool))
        if risk_off and not _is_defensive_theme(theme_code):
            templates = _build_divergence_templates(theme_name, theme_code, symbols, stock_pool) + templates

        normal_templates = _dedupe_candidates(
            _filter_templates_by_allowed_types(
                templates,
                list(generation_profile.get("allowed_strategy_types") or []),
            )
        )[:4]
        for item in normal_templates:
            item["research_task"] = dict(input_data.get("research_task") or {})
        candidates.extend(normal_templates)

    return {"candidates": candidates[:6]}
