"""Bounded report previews and opt-in full candidate recordings."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from typing import Any, Dict, List

from ...domain.targets import _extract_target_codes_from_payload
from ..backtest_report import (
    compact_backtest_metric_payload as _compact_backtest_metric_payload,
    summarize_numeric_series as _summarize_numeric_series,
)
from .metrics import ValidationMetrics

logger = logging.getLogger(__name__)


class ScreeningEvidence(ValidationMetrics):
    _BACKTEST_REPORT_PREVIEW_LIMIT = 12
    _BACKTEST_RESULT_HEAVY_KEYS = frozenset(
        {
            "equity_curve",
            "cash_curve",
            "gross_exposure_curve",
            "net_exposure_curve",
            "trades",
            "fills",
            "orders",
            "positions",
            "round_trip_positions",
            "component_metrics",
            "raw_results",
            "raw_events",
            "samples",
        }
    )

    @staticmethod
    def _count_by_strategy_type(items: List[dict]) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for item in items:
            strategy_type = str(item.get("strategy_type") or "unknown")
            counts[strategy_type] = counts.get(strategy_type, 0) + 1
        return counts

    @classmethod
    def _build_report_entry(cls, candidate: dict) -> dict:
        return {
            "strategy_type": candidate.get("strategy_type"),
            "generator_type": candidate.get("generator_type"),
            "params": cls._compact_json_for_report(candidate.get("params"), max_list_items=8),
            "spawn_reason": candidate.get("spawn_reason"),
            "generation_reason": cls._compact_json_for_report(candidate.get("generation_reason") or {}),
            "target_symbols": candidate.get("target_symbols") or _extract_target_codes_from_payload(candidate),
            "stock_pool": cls._compact_json_for_report(candidate.get("stock_pool") or {}),
            "selection_logic": cls._compact_json_for_report(candidate.get("selection_logic") or []),
            "research_task": cls._compact_research_task(candidate.get("research_task") or {}),
            "event_context": cls._compact_json_for_report(candidate.get("event_context") or {}),
            "tags": list(candidate.get("tags") or [])[:16],
            "constraint_check": cls._compact_json_for_report(candidate.get("constraint_check") or {}),
            "validation_profile": cls._compact_json_for_report(candidate.get("validation_profile") or {}),
            "backtest_outcome": candidate.get("backtest_outcome") or {},
            "backtest_metrics": candidate.get("backtest_metrics") or {},
            "backtest_metrics_contract": candidate.get("backtest_metrics_contract") or {},
        }

    @classmethod
    def _json_size_bytes(cls, value: Any) -> int:
        try:
            return len(json.dumps(value or {}, ensure_ascii=False, default=str).encode("utf-8"))
        except Exception as exc:
            logger.warning("Cannot determine serialized backtest report size (%s): %s", type(exc).__name__, exc)
            return 0

    @classmethod
    def _json_node_summary(cls, value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return {
                "storage_mode": "dropped_large_payload",
                "node_type": "dict",
                "key_count": len(value),
                "keys": [str(key) for key in list(value.keys())[:16]],
                "size_bytes": cls._json_size_bytes(value),
            }
        if isinstance(value, (list, tuple)):
            return {
                "storage_mode": "dropped_large_payload",
                "node_type": "list",
                "item_count": len(value),
                "size_bytes": cls._json_size_bytes(value),
            }
        return {
            "storage_mode": "dropped_large_payload",
            "node_type": type(value).__name__,
            "size_bytes": cls._json_size_bytes(value),
        }

    @classmethod
    def _compact_json_for_report(
        cls,
        value: Any,
        *,
        depth: int = 0,
        max_list_items: int = 12,
        max_dict_items: int = 24,
    ) -> Any:
        if value in (None, "", [], {}):
            return {} if isinstance(value, dict) else [] if isinstance(value, list) else value
        if isinstance(value, (str, int, float, bool)):
            return value
        if depth >= 3:
            return cls._json_node_summary(value)
        if isinstance(value, dict):
            compact: dict[str, Any] = {}
            for key, item in list(value.items())[:max_dict_items]:
                key_text = str(key)
                if item in (None, "", [], {}):
                    continue
                if key_text in cls._BACKTEST_RESULT_HEAVY_KEYS and isinstance(item, (dict, list, tuple)):
                    compact[f"{key_text}_summary"] = cls._json_node_summary(item)
                    continue
                compact[key_text] = cls._compact_json_for_report(
                    item,
                    depth=depth + 1,
                    max_list_items=max_list_items,
                    max_dict_items=max_dict_items,
                )
            if len(value) > max_dict_items:
                compact["truncated_key_count"] = len(value) - max_dict_items
            return compact
        if isinstance(value, (list, tuple)):
            if len(value) > max_list_items:
                preview = list(value)[:max_list_items]
            else:
                preview = list(value)
            return [
                cls._compact_json_for_report(
                    item,
                    depth=depth + 1,
                    max_list_items=max_list_items,
                    max_dict_items=max_dict_items,
                )
                for item in preview
            ] + ([{"truncated_item_count": len(value) - max_list_items}] if len(value) > max_list_items else [])
        return str(value)

    @classmethod
    def _compact_research_task(cls, task: Any) -> dict[str, Any]:
        payload = dict(task or {}) if isinstance(task, dict) else {}
        keys = (
            "task_id",
            "task_key",
            "task_source",
            "opportunity_type",
            "theme_code",
            "event_id",
            "candidate_family",
            "factor_name",
            "validation_focus",
            "target_symbols",
        )
        compact = {key: payload.get(key) for key in keys if payload.get(key) not in (None, "", [], {})}
        if "target_symbols" in compact and isinstance(compact["target_symbols"], list):
            compact["target_symbols"] = list(compact["target_symbols"])[:12]
            compact["target_symbol_count"] = len(payload.get("target_symbols") or [])
        return compact

    @classmethod
    def _compact_event_window_metrics(cls, metrics: Any) -> dict[str, Any]:
        payload = dict(metrics or {}) if isinstance(metrics, dict) else {}
        compact: dict[str, Any] = {}
        scalar_keys = (
            "event_study_mode",
            "event_sample_count",
            "event_anchor_count",
            "control_group_count",
            "event_sample_source",
            "traceable_to_event_samples",
            "event_audit_incomplete",
            "bhar",
            "abnormal_return",
            "total_return",
            "post_event_decay",
            "hit_ratio",
            "estimation_days_used",
            "post_days_used",
        )
        for key in scalar_keys:
            value = payload.get(key)
            if value not in (None, "", [], {}):
                compact[key] = value
        anchors = payload.get("event_time_anchors")
        if isinstance(anchors, list):
            compact["event_time_anchors"] = list(anchors[:8])
            compact["event_time_anchor_count"] = len(anchors)
        return compact

    @classmethod
    def _compact_backtest_result_payload(cls, result: Any) -> dict[str, Any]:
        payload = dict(result or {}) if isinstance(result, dict) else {}
        compact: dict[str, Any] = {}
        scalar_keys = (
            "passed",
            "reason_code",
            "reason",
            "strategy_type",
            "sample_count",
            "required_sample_count",
            "evaluated_code_count",
            "successful_code_count",
            "code_source",
            "primary_layer",
            "primary_validation_layer",
            "validation_focus",
            "candidate_contract_hash",
            "execution_contract_hash",
            "tested_object_hash",
            "candidate_identity_signature",
            "queue_wait_ms",
            "backtest_run_ms",
            "code_run_ms_total",
            "code_run_count",
            "avg_code_ms",
            "kline_cache_hit_count",
            "portfolio_backtest_mode",
            "portfolio_backtest_coverage",
            "implementation_shortfall_model_source",
            "position_assumption",
            "backtest_metrics_contract_status",
        )
        for key in scalar_keys:
            value = payload.get(key)
            if value not in (None, "", [], {}):
                compact[key] = value
        for key in ("evaluated_codes", "successful_codes", "target_codes", "representative_codes"):
            values = list(payload.get(key) or [])
            if values:
                compact[key] = values[:24]
                compact[f"{key}_count"] = len(values)
        for key in ("skipped_codes", "failed_codes"):
            values = [dict(item or {}) for item in list(payload.get(key) or []) if isinstance(item, dict)]
            if values:
                compact[key] = [
                    cls._compact_json_for_report(item, max_list_items=4, max_dict_items=8)
                    for item in values[: cls._BACKTEST_REPORT_PREVIEW_LIMIT]
                ]
                compact[f"{key}_count"] = len(values)
        for key in (
            "thresholds",
            "constraint_check",
            "target_quality_summary",
            "event_window_config",
            "contamination_summary",
            "cost_assumptions",
            "explicit_cost_breakdown",
            "implicit_cost_breakdown",
            "tradability_summary",
            "capacity_summary",
            "implementation_shortfall_components",
            "backtest_assumptions",
            "economic_semantics",
            "oos_validation",
            "failed_metric",
            "backtest_metrics_contract",
        ):
            value = payload.get(key)
            if value not in (None, "", [], {}):
                compact[key] = (
                    deepcopy(value) if key == "backtest_assumptions"
                    else cls._compact_json_for_report(value)
                )
        metrics = _compact_backtest_metric_payload(payload.get("metrics") or {})
        if metrics:
            compact["metrics"] = metrics
        layers = dict(payload.get("layers") or {})
        if layers:
            compact_layers: dict[str, Any] = {}
            for layer_name, layer_payload in layers.items():
                layer = dict(layer_payload or {})
                compact_layers[str(layer_name)] = {
                    "requested_codes": list(layer.get("requested_codes") or [])[:24],
                    "requested_code_count": len(list(layer.get("requested_codes") or [])),
                    "successful_codes": list(layer.get("successful_codes") or [])[:24],
                    "successful_code_count": len(list(layer.get("successful_codes") or [])),
                    "sample_count": int(layer.get("sample_count") or 0),
                    "metrics": _compact_backtest_metric_payload(layer.get("metrics") or {}),
                    "trade_profile": cls._compact_json_for_report(layer.get("trade_profile") or {}),
                    "metrics_source": layer.get("metrics_source"),
                }
            compact["layers"] = compact_layers
        event_metrics = cls._compact_event_window_metrics(payload.get("event_window_metrics") or {})
        if event_metrics:
            compact["event_window_metrics"] = event_metrics
        dropped = sorted(key for key in payload.keys() if key in cls._BACKTEST_RESULT_HEAVY_KEYS)
        if dropped:
            compact["dropped_heavy_fields"] = dropped
        return compact

    @staticmethod
    def _build_candidate_exception_result(candidate: dict, error: BaseException) -> dict:
        return {
            "passed": False,
            "reason_code": "candidate_exception",
            "reason": f"候选策略回测异常: {type(error).__name__}",
            "strategy_type": candidate.get("strategy_type") or "unknown",
            "sample_count": 0,
            "required_sample_count": 0,
            "evaluated_code_count": 0,
            "successful_code_count": 0,
            "evaluated_codes": [],
            "successful_codes": [],
            "target_codes": _extract_target_codes_from_payload(candidate),
            "representative_codes": [],
            "code_source": "candidate_exception",
            "primary_layer": "none",
            "queue_wait_ms": 0.0,
            "backtest_run_ms": 0.0,
            "code_run_ms_total": 0.0,
            "code_run_count": 0,
            "failed_metrics": [],
            "failed_codes": [],
            "skipped_codes": [],
            "metrics": {},
            "error": f"{type(error).__name__}: {error}",
        }

    @staticmethod
    def _annotate_shared_result(candidate: dict, result: dict, *, key: str, reused: bool, reuse_count: int) -> dict:
        payload = deepcopy(dict(result or {}))
        payload["constraint_check"] = dict(candidate.get("constraint_check") or payload.get("constraint_check") or {})
        payload["shared_result_key"] = key
        payload["shared_result_reused"] = bool(reused)
        payload["shared_result_reuse_count"] = max(0, int(reuse_count or 0))
        return payload

    def _apply_result_to_candidate(
        self,
        candidate: dict,
        result: dict,
        passed: List[dict],
        failed: List[dict],
    ) -> dict[str, Any] | None:
        compact_result = self._compact_backtest_result_payload(result)
        candidate["backtest_outcome"] = compact_result
        candidate.pop("backtest_result", None)
        if result.get("reason_code") == "non_tradable_index_target":
            contract = {
                "contract_version": "strategy_factory.backtest_metrics_contract.v1",
                "available": False, "status": "blocked",
                "reason": "non_tradable_index_target",
                "target_codes": list(result.get("target_codes") or []),
            }
            candidate["backtest_metrics_contract"] = contract
            candidate["backtest_metrics"] = {
                "post_cost_sharpe": None, "total_return": None, "max_drawdown": None,
                "trade_count": None, "target_layer_oos_return": None,
                "measurement_unavailable_reason": "non_tradable_index_target",
                "backtest_metrics_contract": contract,
                "backtest_metrics_contract_status": "blocked",
            }
            failed.append(candidate)
            return deepcopy(candidate["backtest_metrics"]) if hasattr(self, "_candidate_recording_results") else None
        derived_trade_metrics = self._derive_trade_validation_metrics(candidate, result)
        metrics_contract = self._build_backtest_metrics_contract(candidate, result)
        for key, value in derived_trade_metrics.items():
            if value not in (None, "", [], {}):
                metrics_contract[key] = value
        metrics_contract["target_layer_oos_return"] = derived_trade_metrics.get("target_layer_oos_return")
        # Keep explicit stability field even when upstream study is absent so
        # downstream contracts can distinguish "missing study" (None) from
        # "field omitted by compaction".
        if "parameter_perturbation_trade_stability" not in metrics_contract:
            metrics_contract["parameter_perturbation_trade_stability"] = derived_trade_metrics.get(
                "parameter_perturbation_trade_stability"
            )
        candidate["backtest_metrics_contract"] = metrics_contract
        compact_event_metrics = self._compact_event_window_metrics(result.get("event_window_metrics") or {})
        candidate["backtest_metrics"] = {
            **dict(result.get("metrics") or {}),
            "constraint_check": dict(result.get("constraint_check") or {}),
            "target_quality_summary": dict(result.get("target_quality_summary") or {}),
            "validation_focus": result.get("validation_focus"),
            "primary_validation_layer": result.get("primary_validation_layer"),
            "event_window_config": dict(result.get("event_window_config") or {}),
            "contamination_summary": dict(result.get("contamination_summary") or {}),
            "cost_assumptions": dict(result.get("cost_assumptions") or {}),
            "explicit_cost_breakdown": dict(result.get("explicit_cost_breakdown") or {}),
            "implicit_cost_breakdown": dict(result.get("implicit_cost_breakdown") or {}),
            "tradability_summary": dict(result.get("tradability_summary") or {}),
            "capacity_summary": dict(result.get("capacity_summary") or {}),
            "implementation_shortfall_model_source": result.get("implementation_shortfall_model_source"),
            "implementation_shortfall_components": dict(result.get("implementation_shortfall_components") or {}),
            "position_assumption": result.get("position_assumption"),
            "execution_summary": dict(result.get("execution_summary") or {}),
            "cash_curve_summary": _summarize_numeric_series(result.get("cash_curve")),
            "gross_exposure_curve_summary": _summarize_numeric_series(result.get("gross_exposure_curve")),
            "net_exposure_curve_summary": _summarize_numeric_series(result.get("net_exposure_curve")),
            "target_layer_metrics": _compact_backtest_metric_payload(
                ((result.get("layers") or {}).get("target") or {}).get("metrics") or {}
            ),
            "representative_layer_metrics": _compact_backtest_metric_payload(
                ((result.get("layers") or {}).get("representative") or {}).get("metrics") or {}
            ),
            "combined_layer_metrics": _compact_backtest_metric_payload(
                ((result.get("layers") or {}).get("combined") or {}).get("metrics") or {}
            ),
            "event_window_metrics": compact_event_metrics,
            "target_layer_oos_return": derived_trade_metrics.get("target_layer_oos_return"),
            "post_cost_sharpe": float((result.get("metrics") or {}).get("sharpe_ratio") or 0.0),
            "backtest_assumptions": dict(result.get("backtest_assumptions") or {}),
            "backtest_metrics_contract": metrics_contract,
            "backtest_metrics_contract_status": metrics_contract.get("status"),
            **derived_trade_metrics,
        }
        recording_metrics = None
        if hasattr(self, "_candidate_recording_results"):
            recording_metrics = deepcopy(candidate["backtest_metrics"])
            for layer in ("target", "representative", "combined"):
                recording_metrics[f"{layer}_layer_metrics"] = deepcopy(
                    ((result.get("layers") or {}).get(layer) or {}).get("metrics") or {}
                )
            recording_metrics["event_window_metrics"] = deepcopy(result.get("event_window_metrics") or {})
        candidate["backtest_metrics"] = _compact_backtest_metric_payload(candidate.get("backtest_metrics") or {})
        if compact_event_metrics:
            candidate["backtest_metrics"]["event_window_metrics"] = compact_event_metrics
        candidate["backtest_metrics"]["backtest_metrics_contract"] = metrics_contract
        candidate["backtest_metrics"]["backtest_metrics_contract_status"] = metrics_contract.get("status")
        for key, value in derived_trade_metrics.items():
            if value not in (None, "", [], {}):
                candidate["backtest_metrics"][key] = value
        if "parameter_perturbation_trade_stability" not in candidate["backtest_metrics"]:
            candidate["backtest_metrics"]["parameter_perturbation_trade_stability"] = derived_trade_metrics.get(
                "parameter_perturbation_trade_stability"
            )
        if result.get("passed"):
            passed.append(candidate)
        else:
            failed.append(candidate)
        return recording_metrics
