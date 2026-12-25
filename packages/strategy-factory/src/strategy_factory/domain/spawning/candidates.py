"""Fields shared by local signal and quota candidates."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class CandidateFields:
    @staticmethod
    def _safe_float(value: Any) -> float:
        try:
            return float(value or 0.0)
        except (TypeError, ValueError) as exc:
            logger.warning("Cannot parse numeric spawner input, using zero (%s): %s", type(exc).__name__, exc)
            return 0.0

    @staticmethod
    def _factor_research(snapshot: dict) -> dict:
        return dict(snapshot.get("factor_research") or {})

    @staticmethod
    def _threshold(field: str, operator: str, threshold: Any, actual: Any, label: Optional[str] = None) -> dict:
        item = {
            "field": field,
            "operator": operator,
            "threshold": threshold,
            "actual": actual,
            "matched": True,
        }
        if label:
            item["label"] = label
        return item

    @staticmethod
    def _build_generation_reason(
        source: str,
        reason: str,
        trigger_signal: Optional[dict] = None,
        trigger_thresholds: Optional[List[dict]] = None,
        quota_fill: Optional[dict] = None,
        kind: str = "signal_trigger",
    ) -> dict:
        return {
            "kind": kind,
            "source": source,
            "summary": reason,
            "trigger_signal": trigger_signal or {},
            "trigger_thresholds": list(trigger_thresholds or []),
            "quota_fill": quota_fill,
        }

    @staticmethod
    def _normalize_text_list(*values: Any, limit: int = 8) -> List[str]:
        items: List[str] = []
        queue = list(values)
        while queue:
            value = queue.pop(0)
            if isinstance(value, (list, tuple, set)):
                queue[:0] = list(value)
                continue
            token = str(value or "").strip()
            if token and token not in items:
                items.append(token)
        return items[: max(1, int(limit or 8))]

    @staticmethod
    def _generated_type_counts(candidates: List[dict]) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for item in list(candidates or []):
            strategy_type = str(item.get("strategy_type") or "").strip()
            if not strategy_type:
                continue
            counts[strategy_type] = counts.get(strategy_type, 0) + 1
        return counts

    @staticmethod
    def _high_precision_candidate_fields(
        *,
        preferred_regime: str,
        avoid_regime: str,
        holding_rationale: str,
        failure_mode: dict,
        entry_selectivity: str = "strict",
        trade_density_preference: str = "low",
        slippage_bps: float = 4.0,
        max_position_pct: float = 0.12,
        capacity_bucket: str = "small",
        min_days: int = 2,
        max_days: int = 8,
        entry_bias: str = "oversold_repair_with_mean_reversion_confirmation",
        exit_bias: str = "mean_reversion_completion_or_rsi_reset",
        event_prefilter: Optional[dict] = None,
        candidate_origin: str = "research_signal",
        event_anchor: Optional[dict[str, Any]] = None,
        target_pool_source: str = "explicit_task",
    ) -> dict:
        event_prefilter_payload = dict(event_prefilter or {})
        resolved_event_anchor = dict(
            event_anchor
            or event_prefilter_payload.get("event_anchor")
            or {}
        )
        cost_grid = {
            "base_case": {
                "commission_rate": 0.00025,
                "slippage_bps": slippage_bps,
                "tradability_filter": True,
                "slippage_model": "fixed",
                "market_impact_bps": 1.0,
            },
            "stress_cases": [
                {
                    "label": "base_plus_50pct_cost",
                    "commission_rate": 0.000375,
                    "slippage_bps": round(slippage_bps * 1.5, 2),
                }
            ],
            "source": "snapshot_local_high_precision",
        }
        validation_profile = {
            "profile": "trade_rule_validation",
            "validation_focus": "candidate_target_only",
            "primary_validation_layer": "target",
            "objective_profile": "high_precision",
            "trade_density_preference": trade_density_preference,
            "regime_required": True,
            "cost_robust_required": True,
            "entry_selectivity": entry_selectivity,
            "preferred_regime": preferred_regime,
            "avoid_regime": avoid_regime,
            "event_prefilter_required": bool(event_prefilter_payload.get("required")),
            "event_prefilter_profile": str(event_prefilter_payload.get("profile") or "").strip() or None,
            "event_prefilter_min_confirmations": (
                int(event_prefilter_payload.get("min_confirmations") or 0)
                if event_prefilter_payload.get("min_confirmations") is not None
                else None
            ),
        }
        hypothesis_artifact = {
            "objective_profile": "high_precision",
            "trade_density_preference": trade_density_preference,
            "entry_selectivity": entry_selectivity,
            "holding_rationale": holding_rationale,
            "failure_mode": dict(failure_mode or {}),
            "cost_sensitivity_grid": dict(cost_grid),
            "capacity_assumption": {
                "max_position_pct": max_position_pct,
                "capacity_bucket": capacity_bucket,
                "symbol_count": 4,
            },
            "market_regime_assumption": {
                "preferred_regime": preferred_regime,
                "avoid_regime": avoid_regime,
            },
            "cost_robust_required": True,
            "event_prefilter": dict(event_prefilter_payload),
            "event_anchor": dict(resolved_event_anchor),
        }
        tags = ["high_precision", "regime_required"]
        if event_prefilter_payload.get("required"):
            tags.append("event_prefilter_required")
        return {
            "validation_profile": validation_profile,
            "holding_horizon": {
                "min_days": min_days,
                "max_days": max_days,
                "expected_turnover_band": trade_density_preference,
            },
            "trade_plan": {
                "entry_bias": entry_bias,
                "exit_bias": exit_bias,
            },
            "holding_rationale": holding_rationale,
            "failure_mode": dict(failure_mode or {}),
            "cost_sensitivity_grid": dict(cost_grid),
            "capacity_assumption": {
                "max_position_pct": max_position_pct,
                "capacity_bucket": capacity_bucket,
                "symbol_count": 4,
            },
            "market_regime_assumption": {
                "summary": holding_rationale,
                "preferred_regime": preferred_regime,
                "avoid_regime": avoid_regime,
            },
            "hypothesis_artifact": hypothesis_artifact,
            "event_prefilter": dict(event_prefilter_payload),
            "candidate_origin": str(candidate_origin or "research_signal").strip() or "research_signal",
            "event_anchor": dict(resolved_event_anchor),
            "target_pool_source": str(target_pool_source or "explicit_task").strip() or "explicit_task",
            "tags": tags,
        }

    @staticmethod
    def _high_precision_margin_divergence_params() -> dict:
        return {
            "fear_threshold": 43,
            "greed_threshold": 60,
            "lookback": 12,
            "rebound_window": 3,
            "repair_drawdown_floor": -0.06,
            "repair_rebound_pct": 0.012,
            "dryup_window": 3,
            "dryup_max_ratio": 0.9,
            "liquidity_window": 8,
            "entry_volume_floor_ratio": 1.0,
            "structure_window": 4,
            "structure_close_location_min": 0.58,
            "structure_body_return_min": 0.002,
            "max_hold_bars": 8,
            "adverse_volume_break_ratio": 0.72,
            "adverse_close_break_pct": -0.012,
            "max_active_symbols": 2,
            "universe_selection_profile": "liquidity_divergence_fit_v1",
        }

    @staticmethod
    def _high_precision_event_structure_breakout_params() -> dict:
        return {
            "breakout_window": 12,
            "breakout_buffer_pct": 0.002,
            "contraction_window": 5,
            "contraction_max_range_ratio": 0.06,
            "volume_window": 8,
            "breakout_volume_ratio_min": 1.0,
            "structure_window": 4,
            "structure_close_location_min": 0.62,
            "structure_body_return_min": 0.003,
            "event_impulse_window": 5,
            "event_impulse_threshold": 0.015,
            "max_hold_bars": 8,
            "breakout_failure_close_buffer": -0.012,
            "adverse_volume_ratio_max": 0.85,
            "max_active_symbols": 3,
            "universe_selection_profile": "event_structure_breakout_fit_v1",
            "event_prefilter_enabled": True,
            "event_prefilter_profile": "announcement_flow_sector_v1",
            "event_prefilter_min_confirmations": 1,
        }

    @classmethod
    def _make(
        cls,
        strategy_type: str,
        params: dict,
        reason: str = "",
        *,
        source: str = "unknown",
        trigger_signal: Optional[dict] = None,
        trigger_thresholds: Optional[List[dict]] = None,
        quota_fill: Optional[dict] = None,
        kind: str = "signal_trigger",
        extras: Optional[dict] = None,
    ) -> dict:
        generation_reason = cls._build_generation_reason(
            source=source,
            reason=reason,
            trigger_signal=trigger_signal,
            trigger_thresholds=trigger_thresholds,
            quota_fill=quota_fill,
            kind=kind,
        )
        payload = {
            "strategy_type": strategy_type,
            "params": params,
            "spawn_reason": reason,
            "generation_reason": generation_reason,
            "trigger_signal": generation_reason["trigger_signal"],
            "trigger_thresholds": generation_reason["trigger_thresholds"],
            "quota_fill": quota_fill,
        }
        if extras:
            payload.update(dict(extras))
        return payload
