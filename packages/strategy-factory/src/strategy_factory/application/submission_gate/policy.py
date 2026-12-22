"""Profile groups, evidence keys and runtime-aware trade families."""

from __future__ import annotations

from ...domain.constants import (
    INCUBATION_ADMISSION_THRESHOLDS,
    LIVE_ADMISSION_THRESHOLDS,
    RESEARCH_ADMISSION_THRESHOLDS,
)

_FACTOR_VALIDATION_TYPES = {"value_factor", "quality_factor", "growth_factor", "multi_factor"}

_TRADE_PRIMARY_PROFILES = {"trade_rule_validation", "event_trade_validation", "macro_regime_validation"}

_ADMISSION_LEVEL_ORDER = ("research", "incubation", "live")

_ADMISSION_THRESHOLD_SETS = {
    "research": RESEARCH_ADMISSION_THRESHOLDS,
    "incubation": INCUBATION_ADMISSION_THRESHOLDS,
    "live": LIVE_ADMISSION_THRESHOLDS,
}

_SUPPLEMENTAL_STATISTICAL_FIELDS = {
    "wf_ic_ir",
    "pkf_ic",
    "bootstrap_ci_lower",
    "param_sensitivity",
    "period_robustness",
    "run_correction_mode",
    "raw_sharpe_proxy",
    "deflated_sharpe_proxy",
    "pbo_proxy",
    "reality_check_pvalue_proxy",
    "spa_pvalue_proxy",
    "multiple_testing_mode",
    "deflated_sharpe_ratio",
    "deflated_sharpe_reference_sharpe",
    "deflated_sharpe_effective_trials",
    "pbo",
    "white_reality_check_pvalue",
    "hansen_spa_pvalue",
    "multiple_testing",
    "multiple_testing_cohort_mode",
    "multiple_testing_panel_symbols",
    "multiple_testing_panel_size",
    "cohort_effective_trials",
    "batch_correlation_mode",
    "batch_correlation_multiplier",
    "batch_correlation_sibling_count",
}

_TARGET_ONLY_VALIDATION_FOCUSES = {"candidate_target_only", "event_target_only", "target_only"}

_NON_PROMOTABLE_VALIDATION_GRADES = {"D"}

_NON_PROMOTABLE_REVIEW_DECISIONS = {"reject", "revise", "retire", "drop", "defer", "watch", "observe", "paper"}

_NON_PROMOTABLE_REVIEW_RECOMMENDATIONS = {"reject", "revise", "defer", "observe_only", "paper_only"}

_LLM_CORRELATED_GENERATOR_MODES = {"external_llm", "pipeline_staged", "llm_proxy", "llm_proxy_fallback"}

# === DEV-V1 P3: D→C 升级 family 集合 toggle 化 ===
# 基础集合(永远启用)
_BASE_TRADE_AWARE_FAMILIES = frozenset({"momentum", "ma_cross", "quality_factor"})

# 候选扩展集合 — env STRATEGY_FACTORY_TRADE_AWARE_EXTRA_FAMILIES 灰度推时,
# 只有在白名单内的 family 会被实际加入,防止误配置(如 reverse-only 类型)。
_CANDIDATE_EXTRA_FAMILIES = frozenset(
    {
        "volatility_breakout",  # 占 48% 候选,优先验证
        "value_factor",
        "sector_rotation",
        "macro_timing",
        "growth_factor",
        "north_capital_track",
        "event_structure_breakout",
    }
)


def _resolve_trade_aware_families() -> frozenset:
    """运行时解析 D→C 升级允许的 family 集合,按当前配置求值。"""
    try:
        from strategy_factory.application._runtime_toggles import (
            trade_aware_extra_families,
        )

        extras_raw = trade_aware_extra_families()
    except Exception:
        extras_raw = frozenset()
    extras_safe = extras_raw & _CANDIDATE_EXTRA_FAMILIES
    return _BASE_TRADE_AWARE_FAMILIES | extras_safe


class _TradeAwareFamiliesProxy:
    """模拟 frozenset 接口,但每次访问都重新解析 toggle。

    现有调用点 (`x in _TRADE_AWARE_VALIDATION_GRADE_FAMILIES`) 零修改即可适配。
    """

    __slots__ = ()

    def __contains__(self, item) -> bool:
        return item in _resolve_trade_aware_families()

    def __iter__(self):
        return iter(_resolve_trade_aware_families())

    def __len__(self) -> int:
        return len(_resolve_trade_aware_families())

    def __repr__(self) -> str:
        return f"_TradeAwareFamiliesProxy({set(_resolve_trade_aware_families())!r})"

    def __eq__(self, other) -> bool:
        return _resolve_trade_aware_families() == other

    def __hash__(self) -> int:  # 防止 mutable warning,通常 set 不被当成 dict key 用
        return hash(_BASE_TRADE_AWARE_FAMILIES)


_TRADE_AWARE_VALIDATION_GRADE_FAMILIES = _TradeAwareFamiliesProxy()

_INCUBATION_OBSERVE_TARGET_LAYER_OOS_SOFT_BAND = 0.03

_INCUBATION_OBSERVE_MDD_SOFT_BAND = 0.03

_INCUBATION_OBSERVE_POST_COST_SHARPE_FLOOR = 0.55

_INCUBATION_OBSERVE_TRADE_COUNT_FLOOR = 8.0

_TREND_EXECUTABLE_DSL_TYPES = {"ma_cross", "momentum", "volatility_breakout", "event_structure_breakout"}

_PROXY_RUNTIME_FACTOR_TYPES = {"quality_factor", "value_factor", "growth_factor"}

_CORE_BACKTEST_METRIC_FIELDS = (
    "sharpe_ratio",
    "post_cost_sharpe",
    "total_return",
    "target_layer_oos_return",
    "oos_validation",
    "target_layer_abnormal_return",
    "trade_count",
    "trades_count",
    "max_drawdown",
    "win_rate",
    "profit_factor",
    "expectancy",
    "expectancy_return",
    "avg_win",
    "avg_loss",
    "payoff_ratio",
    "breakeven_win_rate",
    "gross_profit",
    "gross_loss",
    "avg_holding_days",
    "turnover_proxy",
    "event_window_hit_ratio",
    "post_event_decay",
    "trade_density",
    "parameter_perturbation_trade_stability",
    "trade_distribution",
    "trade_profile_available",
    "trade_profile_source",
    "trade_profile_aggregation",
    "validation_focus",
    "primary_validation_layer",
    "code_source",
    "target_codes",
)
