"""Keep target, representative and combined validation samples distinct."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..backtest_events import EventWindowMetrics
from ..backtest_portfolio import PortfolioMetrics
from .execution import CodeRuns
from .plan import ScreeningPlan


@dataclass(slots=True)
class PrimaryLayer:
    name: str
    results: list[dict]
    metrics: dict
    sample_audit: dict


@dataclass(slots=True)
class LayerEvidence:
    primary: PrimaryLayer
    layers: dict
    event_window_metrics: dict
    event_window_config: dict
    contamination_summary: dict


def select_primary_layer(
    validation_focus: str, layer_results: dict[str, list[dict]], results: list[dict],
    target_metrics: dict, combined_metrics: dict,
) -> PrimaryLayer:
    if validation_focus == "event_target_only":
        primary_results = layer_results["target"]
        primary_layer = "target"
    elif validation_focus == "broad_generalization":
        primary_results = results
        primary_layer = "combined"
    else:
        primary_results = layer_results["target"] if layer_results["target"] else results
        primary_layer = "target" if layer_results["target"] else "combined"
    primary_metrics_payload = (
        target_metrics
        if primary_layer == "target"
        else combined_metrics
    )
    if primary_layer == "target" and not target_metrics:
        primary_metrics_payload = combined_metrics
    sample_audit = (
        dict(primary_metrics_payload or {})
        if bool((primary_metrics_payload or {}).get("portfolio_engine_used"))
        else (dict(primary_results[0] or {}) if primary_results else (dict(results[0] or {}) if results else {}))
    )
    return PrimaryLayer(primary_layer, primary_results, primary_metrics_payload, sample_audit)


class LayerAnalysis(PortfolioMetrics, EventWindowMetrics):
    async def _analyze_layers(
        self,
        plan: ScreeningPlan,
        runs: CodeRuns,
        engine: Any,
        run_portfolio: Callable[..., Awaitable[dict | None]],
    ) -> LayerEvidence:
        candidate = plan.candidate
        assumptions = plan.assumptions
        research_task = plan.research_task
        results = runs.results
        layer_results = runs.layer_results
        successful_codes = runs.successful_codes
        layer_successful_codes = runs.layer_successful_codes
        target_portfolio_metrics = await run_portfolio(
            candidate=candidate,
            engine=engine,
            codes=layer_successful_codes["target"],
            assumptions=assumptions,
        )
        combined_portfolio_metrics = await run_portfolio(
            candidate=candidate,
            engine=engine,
            codes=successful_codes,
            assumptions=assumptions,
        )

        target_metrics = target_portfolio_metrics or self._summarize_result_set(
            layer_results["target"],
            target_weight_scheme=assumptions.target_weight_scheme,
            initial_capital=assumptions.initial_capital,
            target_weight_map=assumptions.target_weight_map,
        )
        representative_metrics = self._summarize_result_set(
            layer_results["representative"],
            target_weight_scheme=assumptions.target_weight_scheme,
            initial_capital=assumptions.initial_capital,
        )
        combined_metrics = combined_portfolio_metrics or self._summarize_result_set(
            results,
            target_weight_scheme=assumptions.target_weight_scheme,
            initial_capital=assumptions.initial_capital,
            target_weight_map=assumptions.target_weight_map,
        )
        target_trade_profile = self._aggregate_trade_profile_metrics(
            layer_results["target"],
            initial_capital=assumptions.initial_capital,
        )
        representative_trade_profile = self._aggregate_trade_profile_metrics(
            layer_results["representative"],
            initial_capital=assumptions.initial_capital,
        )
        combined_trade_profile = self._aggregate_trade_profile_metrics(
            results,
            initial_capital=assumptions.initial_capital,
        )
        if target_metrics and not target_metrics.get("trade_profile_available"):
            target_metrics = {**target_metrics, **target_trade_profile}
        if representative_metrics and not representative_metrics.get("trade_profile_available"):
            representative_metrics = {**representative_metrics, **representative_trade_profile}
        if combined_metrics and not combined_metrics.get("trade_profile_available"):
            combined_metrics = {**combined_metrics, **combined_trade_profile}
        event_window_metrics = self._build_event_window_metrics(
            candidate=candidate,
            target_results=layer_results["target"],
            representative_results=layer_results["representative"],
            fallback_results=results,
            research_task=research_task,
            target_weight_scheme=assumptions.target_weight_scheme,
            initial_capital=assumptions.initial_capital,
            target_weight_map=assumptions.target_weight_map,
        )
        primary = select_primary_layer(
            plan.validation_focus, layer_results, results, target_metrics, combined_metrics,
        )
        layers = {
            "target": {
                "requested_codes": plan.target_codes,
                "successful_codes": layer_successful_codes["target"],
                "sample_count": len(layer_results["target"]),
                "metrics": target_metrics,
                "trade_profile": target_trade_profile,
                "metrics_source": "portfolio_engine" if target_portfolio_metrics else "proxy_aggregation",
            },
            "representative": {
                "requested_codes": plan.representative_codes,
                "successful_codes": layer_successful_codes["representative"],
                "sample_count": len(layer_results["representative"]),
                "metrics": representative_metrics,
                "trade_profile": representative_trade_profile,
                "metrics_source": "proxy_aggregation",
            },
            "combined": {
                "requested_codes": plan.evaluated_codes,
                "successful_codes": successful_codes,
                "sample_count": len(results),
                "metrics": combined_metrics,
                "trade_profile": combined_trade_profile,
                "metrics_source": "portfolio_engine" if combined_portfolio_metrics else "proxy_aggregation",
            },
        }
        return LayerEvidence(
            primary, layers, event_window_metrics, _event_windows(research_task), _contamination(plan, primary.name),
        )


def _event_windows(research_task: dict) -> dict:
    return {
        "event_window": dict(research_task.get("event_window") or {}),
        "estimation_window": dict(research_task.get("estimation_window") or {}),
        "holding_window": dict(research_task.get("holding_window") or {}),
    }


def _contamination(plan: ScreeningPlan, primary_layer: str) -> dict:
    representative_count = sum(code not in plan.target_set for code in plan.evaluated_codes)
    return {
        "validation_focus": plan.validation_focus,
        "target_code_count": len(plan.target_codes),
        "representative_code_count": representative_count,
        "representative_included": bool(representative_count),
        "mixed_layer_used": primary_layer == "combined",
    }
