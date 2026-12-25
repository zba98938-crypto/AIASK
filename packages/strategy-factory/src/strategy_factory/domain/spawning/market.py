"""Generate sentiment, volatility and fund-flow signals in market observation order."""

from __future__ import annotations

from typing import List

from ..targets import _normalize_target_codes
from .anchors import EventAnchors
from .parameters import ParameterSampling


class MarketSignals(EventAnchors, ParameterSampling):
    def _from_fear_greed(self, snapshot: dict) -> List[dict]:
        out: List[dict] = []
        fear_greed = snapshot.get("fear_greed_index", 50)
        if fear_greed < 30:
            out.append(
                self._make(
                    "margin_divergence",
                    self._high_precision_margin_divergence_params(),
                    f"恐贪{fear_greed}，高精度流动性背离修复",
                    source="fear_greed",
                    trigger_signal={"field": "fear_greed_index", "value": fear_greed, "level": "fear"},
                    trigger_thresholds=[self._threshold("fear_greed_index", "<", 30, fear_greed, "恐贪阈值")],
                    extras=self._high_precision_candidate_fields(
                        preferred_regime="liquidity_repair_with_volume_reexpansion",
                        avoid_regime="volume_vacuum_or_failed_rebound",
                        holding_rationale="只在恐慌释放后出现缩量止跌、放量修复和结构转强共振时参与，避免把普通反抽误当成修复。",
                        failure_mode={
                            "primary_failure_mode": "failed_rebound_after_liquidity_dryup",
                            "secondary_failure_mode": "false_reexpansion",
                        },
                        entry_bias="liquidity_divergence_repair_confirmation",
                        exit_bias="liquidity_break_or_time_stop",
                    ),
                )
            )
            out.append(
                self._make(
                    "value_factor",
                    {"lookback": 60, "buy_quantile": 0.85, "sell_quantile": 0.15},
                    f"恐贪{fear_greed}，恐惧期精选价值",
                    source="fear_greed",
                    trigger_signal={"field": "fear_greed_index", "value": fear_greed, "level": "fear"},
                    trigger_thresholds=[self._threshold("fear_greed_index", "<", 30, fear_greed, "恐贪阈值")],
                )
            )
        elif fear_greed > 70:
            out.append(
                self._make(
                    "momentum",
                    {"lookback": 5, "threshold": 0.01},
                    f"恐贪{fear_greed}，贪婪期短周期动量",
                    source="fear_greed",
                    trigger_signal={"field": "fear_greed_index", "value": fear_greed, "level": "greed"},
                    trigger_thresholds=[self._threshold("fear_greed_index", ">", 70, fear_greed, "恐贪阈值")],
                )
            )
            out.append(
                self._make(
                    "momentum",
                    {"lookback": 10, "threshold": 0.02},
                    f"恐贪{fear_greed}，贪婪期中周期动量",
                    source="fear_greed",
                    trigger_signal={"field": "fear_greed_index", "value": fear_greed, "level": "greed"},
                    trigger_thresholds=[self._threshold("fear_greed_index", ">", 70, fear_greed, "恐贪阈值")],
                )
            )
            out.append(
                self._make(
                    "growth_factor",
                    {"lookback": 40, "buy_quantile": 0.85, "sell_quantile": 0.15},
                    f"恐贪{fear_greed}，贪婪期成长加速",
                    source="fear_greed",
                    trigger_signal={"field": "fear_greed_index", "value": fear_greed, "level": "greed"},
                    trigger_thresholds=[self._threshold("fear_greed_index", ">", 70, fear_greed, "恐贪阈值")],
                )
            )
        else:
            out.append(
                self._make(
                    "ma_cross",
                    {"short_period": 5, "long_period": 20},
                    f"恐贪{fear_greed}，中性标准均线",
                    source="fear_greed",
                    trigger_signal={"field": "fear_greed_index", "value": fear_greed, "level": "neutral"},
                    trigger_thresholds=[
                        self._threshold("fear_greed_index", ">=", 30, fear_greed, "恐贪下界"),
                        self._threshold("fear_greed_index", "<=", 70, fear_greed, "恐贪上界"),
                    ],
                )
            )
            out.append(
                self._make(
                    "momentum",
                    {"lookback": 20, "threshold": 0.02},
                    f"恐贪{fear_greed}，中性标准动量",
                    source="fear_greed",
                    trigger_signal={"field": "fear_greed_index", "value": fear_greed, "level": "neutral"},
                    trigger_thresholds=[
                        self._threshold("fear_greed_index", ">=", 30, fear_greed, "恐贪下界"),
                        self._threshold("fear_greed_index", "<=", 70, fear_greed, "恐贪上界"),
                    ],
                )
            )
        return out

    def _from_volatility(self, snapshot: dict) -> List[dict]:
        out: List[dict] = []
        volatility = snapshot.get("fg_components", {}).get("volatility", 50)
        if volatility < 35:
            out.append(
                self._make(
                    "ma_cross",
                    {"short_period": 10, "long_period": 60},
                    f"波动率{volatility}，高波动长周期均线",
                    source="volatility",
                    trigger_signal={"field": "fg_components.volatility", "value": volatility},
                    trigger_thresholds=[self._threshold("fg_components.volatility", "<", 35, volatility, "波动率阈值")],
                )
            )
            out.append(
                self._make(
                    "macro_timing",
                    {"fear_threshold": 24, "greed_threshold": 74, "lookback": 36},
                    f"波动率{volatility}，高精度宏观择时",
                    source="volatility",
                    trigger_signal={"field": "fg_components.volatility", "value": volatility},
                    trigger_thresholds=[self._threshold("fg_components.volatility", "<", 35, volatility, "波动率阈值")],
                    extras=self._high_precision_candidate_fields(
                        preferred_regime="panic_repair_with_volatility_stabilization",
                        avoid_regime="mid_regime_whipsaw",
                        holding_rationale="只有在高波动后恐慌修复且波动结构开始稳定时才入场，避免宏观噪声来回打脸。",
                        failure_mode={
                            "primary_failure_mode": "regime_whipsaw",
                            "secondary_failure_mode": "late_entry_after_volatility_spike",
                        },
                        max_position_pct=0.14,
                        capacity_bucket="mid",
                        min_days=6,
                        max_days=24,
                        entry_bias="panic_repair_after_regime_confirmation",
                        exit_bias="greed_extreme_or_regime_break",
                    ),
                )
            )
        elif volatility > 65:
            out.append(
                self._make(
                    "ma_cross",
                    {"short_period": 3, "long_period": 15},
                    f"波动率{volatility}，低波动短周期均线",
                    source="volatility",
                    trigger_signal={"field": "fg_components.volatility", "value": volatility},
                    trigger_thresholds=[self._threshold("fg_components.volatility", ">", 65, volatility, "波动率阈值")],
                )
            )
        return out

    def _from_fund_flow(self, snapshot: dict) -> List[dict]:
        out: List[dict] = []
        north_3d = snapshot.get("north_fund_3d_net", 0)
        margin_5d = snapshot.get("margin_5d_change_pct", 0)
        out.extend(self._north_flow_candidates(snapshot, north_3d))
        out.extend(self._margin_candidates(snapshot, margin_5d))
        return out

    def _north_flow_candidates(self, snapshot: dict, north_3d: float) -> List[dict]:
        out: List[dict] = []
        if north_3d > 5_000_000_000:
            north_anchor = self._snapshot_event_anchor(
                snapshot,
                source="fund_flow",
                trigger_signal={"field": "north_fund_3d_net", "value": north_3d},
            )
            north_prefilter = self._build_event_prefilter(
                observed_sources=["fund_flow"],
                evidence_summary=f"north_fund_3d_net:{north_3d:.0f}",
                event_anchor=north_anchor,
                confirmation_count=1,
                anchor_strength=north_anchor.get("strength"),
                required=True,
            )
            if self._event_anchor_has_explicit_source(north_anchor):
                out.append(
                    self._make(
                        "event_structure_breakout",
                        self._high_precision_event_structure_breakout_params(),
                        f"北向3日净流入{north_3d / 1e8:.0f}亿，高精度事件结构突破",
                        source="fund_flow",
                        trigger_signal={"field": "north_fund_3d_net", "value": north_3d},
                        trigger_thresholds=[
                            self._threshold("north_fund_3d_net", ">", 5_000_000_000, north_3d, "北向净流入阈值")
                        ],
                        extras=self._high_precision_candidate_fields(
                            preferred_regime="event_follow_through_with_structure_confirmation",
                            avoid_regime="false_breakout_or_post_event_mean_reversion",
                            holding_rationale="只在资金显著回流后等待缩量整理并放量突破再参与，避免把普通脉冲误当成结构延续。",
                            failure_mode={
                                "primary_failure_mode": "false_breakout_after_flow_impulse",
                                "secondary_failure_mode": "cost_drag_after_chasing_extension",
                            },
                            entry_selectivity="strict_event_breakout",
                            max_position_pct=0.14,
                            capacity_bucket="mid",
                            min_days=3,
                            max_days=12,
                            entry_bias="event_structure_breakout_confirmation",
                            exit_bias="breakout_failure_or_time_stop",
                            event_prefilter=north_prefilter,
                            candidate_origin="research_signal",
                            event_anchor=north_anchor,
                            target_pool_source="event_anchor"
                            if _normalize_target_codes(north_anchor.get("target_symbols"), limit=6)
                            else "static_fallback",
                        ),
                    )
                )
            out.append(
                self._make(
                    "growth_factor",
                    {"lookback": self._jitter(40, 30, 60), "buy_quantile": 0.85, "sell_quantile": 0.15},
                    f"北向3日净流入{north_3d / 1e8:.0f}亿，成长加速",
                    source="fund_flow",
                    trigger_signal={"field": "north_fund_3d_net", "value": north_3d},
                    trigger_thresholds=[
                        self._threshold("north_fund_3d_net", ">", 5_000_000_000, north_3d, "北向净流入阈值")
                    ],
                )
            )
            out.append(
                self._make(
                    "quality_factor",
                    {"lookback": self._jitter(60, 40, 80), "buy_quantile": 0.8, "sell_quantile": 0.2},
                    f"北向3日净流入{north_3d / 1e8:.0f}亿，质量优选",
                    source="fund_flow",
                    trigger_signal={"field": "north_fund_3d_net", "value": north_3d},
                    trigger_thresholds=[
                        self._threshold("north_fund_3d_net", ">", 5_000_000_000, north_3d, "北向净流入阈值")
                    ],
                )
            )
        elif north_3d < -5_000_000_000:
            out.append(
                self._make(
                    "value_factor",
                    {"lookback": self._jitter(60, 40, 80), "buy_quantile": 0.85, "sell_quantile": 0.15},
                    f"北向3日净流出{abs(north_3d) / 1e8:.0f}亿，价值防御",
                    source="fund_flow",
                    trigger_signal={"field": "north_fund_3d_net", "value": north_3d},
                    trigger_thresholds=[
                        self._threshold("north_fund_3d_net", "<", -5_000_000_000, north_3d, "北向净流出阈值")
                    ],
                )
            )
            out.append(
                self._make(
                    "macro_timing",
                    {"fear_threshold": 24, "greed_threshold": 74, "lookback": 36},
                    f"北向3日净流出{abs(north_3d) / 1e8:.0f}亿，高精度宏观择时",
                    source="fund_flow",
                    trigger_signal={"field": "north_fund_3d_net", "value": north_3d},
                    trigger_thresholds=[
                        self._threshold("north_fund_3d_net", "<", -5_000_000_000, north_3d, "北向净流出阈值")
                    ],
                    extras=self._high_precision_candidate_fields(
                        preferred_regime="panic_repair_with_volatility_stabilization",
                        avoid_regime="mid_regime_whipsaw",
                        holding_rationale="北向明显撤退后只等待风险偏好修复再参与，避免在中性阶段来回切换。",
                        failure_mode={
                            "primary_failure_mode": "regime_whipsaw",
                            "secondary_failure_mode": "false_risk_repair",
                        },
                        max_position_pct=0.14,
                        capacity_bucket="mid",
                        min_days=6,
                        max_days=24,
                        entry_bias="panic_repair_after_regime_confirmation",
                        exit_bias="greed_extreme_or_regime_break",
                    ),
                )
            )
        return out

    def _margin_candidates(self, snapshot: dict, margin_5d: float) -> List[dict]:
        out: List[dict] = []
        if margin_5d > 2.0:
            margin_anchor = self._snapshot_event_anchor(
                snapshot,
                source="fund_flow",
                trigger_signal={"field": "margin_5d_change_pct", "value": margin_5d},
            )
            margin_prefilter = self._build_event_prefilter(
                observed_sources=["fund_flow"],
                evidence_summary=f"margin_5d_change_pct:{margin_5d:.2f}",
                event_anchor=margin_anchor,
                confirmation_count=1,
                anchor_strength=margin_anchor.get("strength"),
                required=True,
            )
            if self._event_anchor_has_explicit_source(margin_anchor):
                out.append(
                    self._make(
                        "event_structure_breakout",
                        self._high_precision_event_structure_breakout_params(),
                        f"融资5日增速{margin_5d:.1f}%，高精度事件结构突破",
                        source="fund_flow",
                        trigger_signal={"field": "margin_5d_change_pct", "value": margin_5d},
                        trigger_thresholds=[
                            self._threshold("margin_5d_change_pct", ">", 2.0, margin_5d, "融资增速阈值")
                        ],
                        extras=self._high_precision_candidate_fields(
                            preferred_regime="event_follow_through_with_structure_confirmation",
                            avoid_regime="false_breakout_or_post_event_mean_reversion",
                            holding_rationale="只有在融资脉冲后出现缩量整理并放量突破时才参与，避免在纯脉冲扩张阶段直接追高。",
                            failure_mode={
                                "primary_failure_mode": "breakout_without_follow_through",
                                "secondary_failure_mode": "overtrading",
                            },
                            entry_selectivity="strict_event_breakout",
                            max_position_pct=0.14,
                            capacity_bucket="mid",
                            min_days=3,
                            max_days=12,
                            entry_bias="event_structure_breakout_confirmation",
                            exit_bias="breakout_failure_or_time_stop",
                            event_prefilter=margin_prefilter,
                            candidate_origin="research_signal",
                            event_anchor=margin_anchor,
                            target_pool_source="event_anchor"
                            if _normalize_target_codes(margin_anchor.get("target_symbols"), limit=6)
                            else "static_fallback",
                        ),
                    )
                )
            out.append(
                self._make(
                    "momentum",
                    {"lookback": self._jitter(5, 3, 10), "threshold": 0.01},
                    f"融资5日增速{margin_5d:.1f}%，短周期动量",
                    source="fund_flow",
                    trigger_signal={"field": "margin_5d_change_pct", "value": margin_5d},
                    trigger_thresholds=[self._threshold("margin_5d_change_pct", ">", 2.0, margin_5d, "融资增速阈值")],
                )
            )
        elif margin_5d < -2.0:
            out.append(
                self._make(
                    "margin_divergence",
                    self._high_precision_margin_divergence_params(),
                    f"融资5日降速{abs(margin_5d):.1f}%，高精度流动性修复",
                    source="fund_flow",
                    trigger_signal={"field": "margin_5d_change_pct", "value": margin_5d},
                    trigger_thresholds=[self._threshold("margin_5d_change_pct", "<", -2.0, margin_5d, "融资降速阈值")],
                    extras=self._high_precision_candidate_fields(
                        preferred_regime="liquidity_repair_with_volume_reexpansion",
                        avoid_regime="volume_vacuum_or_failed_rebound",
                        holding_rationale="融资回落后只等待缩量止跌、放量修复和结构转强共振再参与，优先低频高胜率而不是频繁抄底。",
                        failure_mode={
                            "primary_failure_mode": "failed_rebound_after_liquidity_dryup",
                            "secondary_failure_mode": "cost_fragility",
                        },
                        entry_bias="liquidity_divergence_repair_confirmation",
                        exit_bias="liquidity_break_or_time_stop",
                    ),
                )
            )
        return out
