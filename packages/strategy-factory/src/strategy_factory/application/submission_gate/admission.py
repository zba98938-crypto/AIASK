"""Collect evidence for each admission level. Final decisions belong to the admission authority."""

from __future__ import annotations

from typing import Any, Optional

from ...domain.constants import STRATEGY_FACTORY_SPEC_COMPLETENESS_MODE
from ..quality_reporting import normalize_quality_gate_result
from ..research_protocol_contract import evaluate_research_validation_contract_admission
from .adjustment import resolve_attempt_adjustment
from .normalize import (
    _materialize_backtest_metrics_contract,
    _merge_authoritative_backtest_metrics,
    _merge_review_decision,
    _normalize_text,
)
from .policy import _ADMISSION_LEVEL_ORDER, _TRADE_PRIMARY_PROFILES
from .precision import (
    _evaluate_high_precision_admission,
    _resolve_research_protocol_observed_payload,
)
from .profiles import _resolve_research_protocol_submission_adapter
from .review import _review_stage_blockers, _target_risk_binding_reasons
from .statistical import _evaluate_statistical_admission, _merge_text_items
from .trade import _evaluate_trade_profile_for_admission


def _attach_admission_evaluations(
    strategy: dict,
    profile: dict[str, Any],
    gate: dict[str, Any],
    *,
    risk_report: Optional[dict] = None,
    validation_report: Optional[dict] = None,
    backtest_metrics: Optional[dict] = None,
) -> dict[str, Any]:
    normalized_gate = normalize_quality_gate_result(gate)
    materialized_backtest_metrics = _materialize_backtest_metrics_contract(backtest_metrics)
    admission_metric_gate = normalize_quality_gate_result(
        _merge_authoritative_backtest_metrics(normalized_gate, materialized_backtest_metrics)
    )
    attempt_adjustment = resolve_attempt_adjustment(strategy, gate=normalized_gate)
    evaluations: dict[str, dict[str, Any]] = {}
    profile_name = str(profile.get("profile") or "").strip().lower()
    research_only_due_to_trade_audit_gap = bool(normalized_gate.get("research_only_due_to_trade_audit_gap"))
    research_protocol_adapter = _resolve_research_protocol_submission_adapter(strategy)
    research_protocol_evaluation = evaluate_research_validation_contract_admission(
        research_protocol_adapter,
        observed=_resolve_research_protocol_observed_payload(
            strategy,
            backtest_metrics=materialized_backtest_metrics,
        ),
        spec_completeness_mode=STRATEGY_FACTORY_SPEC_COMPLETENESS_MODE,
    )
    research_protocol_available = bool(research_protocol_evaluation.get("available"))
    research_protocol_review_decision = (
        str(research_protocol_evaluation.get("review_decision") or "pending").strip().lower()
    )
    research_protocol_blockers = list(research_protocol_evaluation.get("blocking_reasons") or [])
    research_protocol_warnings = list(research_protocol_evaluation.get("warnings") or [])
    high_precision_evaluation = _evaluate_high_precision_admission(
        strategy,
        profile,
        normalized_gate,
        backtest_metrics=materialized_backtest_metrics,
    )
    high_precision_available = bool(high_precision_evaluation.get("available"))
    high_precision_review_decision = _normalize_text(high_precision_evaluation.get("decision") or "pass") or "pass"
    high_precision_blockers = list(high_precision_evaluation.get("blocking_reasons") or [])
    high_precision_warnings = list(high_precision_evaluation.get("warnings") or [])
    merged_gate_b_review_decision = _merge_review_decision(
        research_protocol_review_decision if research_protocol_available else "pass",
        high_precision_review_decision if high_precision_available else "pass",
    )

    if research_protocol_available:
        merged_gate_payload = {
            **normalized_gate,
            "warnings": _merge_text_items(normalized_gate.get("warnings"), research_protocol_warnings),
            "business_admission_decision": dict(
                research_protocol_evaluation.get("business_admission_decision") or {}
            ),
            "benchmark_comparison": dict(research_protocol_evaluation.get("benchmark_comparison") or {}),
            "cost_sensitivity_summary": dict(research_protocol_evaluation.get("cost_sensitivity_summary") or {}),
            "cash_sleeve_audit": dict(research_protocol_evaluation.get("cash_sleeve_audit") or {}),
            "family_holding_bucket": dict(research_protocol_evaluation.get("family_holding_bucket") or {}),
            "gate_b_review_decision": merged_gate_b_review_decision,
            "artifact_ids": list(research_protocol_evaluation.get("artifact_ids") or []),
            "retrieval_context_ids": list(research_protocol_evaluation.get("retrieval_context_ids") or []),
            "prediction_trace_id": research_protocol_evaluation.get("prediction_trace_id"),
        }
        if research_protocol_review_decision in {"revise", "reject"}:
            merged_gate_payload.update(
                {
                    "passed": False,
                    "passed_strict": False,
                    "provisional_pass": False,
                    "reasons": _merge_text_items(normalized_gate.get("reasons"), research_protocol_blockers),
                }
            )
        normalized_gate = normalize_quality_gate_result(merged_gate_payload)
    if high_precision_available:
        merged_gate_payload = {
            **normalized_gate,
            "warnings": _merge_text_items(normalized_gate.get("warnings"), high_precision_warnings),
            "objective_profile": high_precision_evaluation.get("objective_profile"),
            "precision_readiness": high_precision_evaluation.get("precision_readiness"),
            "regime_validation_summary": dict(high_precision_evaluation.get("regime_validation_summary") or {}),
            "cost_robustness_summary": dict(high_precision_evaluation.get("cost_robustness_summary") or {}),
            "trade_density_summary": dict(high_precision_evaluation.get("trade_density_summary") or {}),
            "event_prefilter_summary": dict(high_precision_evaluation.get("event_prefilter_summary") or {}),
            "event_anchor_summary": dict(high_precision_evaluation.get("event_anchor_summary") or {}),
            "backtest_metrics_contract_status": normalized_gate.get("backtest_metrics_contract_status"),
            "gate_b_review_decision": merged_gate_b_review_decision,
        }
        if high_precision_review_decision in {"revise", "reject"}:
            merged_gate_payload.update(
                {
                    "passed": False,
                    "passed_strict": False,
                    "provisional_pass": False,
                    "reasons": _merge_text_items(normalized_gate.get("reasons"), high_precision_blockers),
                }
            )
        normalized_gate = normalize_quality_gate_result(merged_gate_payload)

    for admission_level in _ADMISSION_LEVEL_ORDER:
        if profile_name in _TRADE_PRIMARY_PROFILES:
            stage_result = _evaluate_trade_profile_for_admission(
                strategy,
                profile,
                admission_metric_gate,
                risk_report,
                admission_level=admission_level,
                attempt_adjustment=attempt_adjustment,
            )
        else:
            stage_result = _evaluate_statistical_admission(
                strategy,
                profile,
                normalized_gate,
                admission_level=admission_level,
                attempt_adjustment=attempt_adjustment,
            )
        review_blockers, review_context = _review_stage_blockers(
            strategy,
            admission_level=admission_level,
            validation_report=validation_report,
            gate=normalized_gate,
        )
        stage_reasons = _merge_text_items(stage_result.get("reasons"), review_blockers)
        stage_warnings = list(stage_result.get("warnings") or [])
        target_risk_reasons = _target_risk_binding_reasons(strategy, risk_report, materialized_backtest_metrics)
        if admission_level in {"incubation", "live"}:
            stage_reasons = _merge_text_items(stage_reasons, target_risk_reasons)
        else:
            stage_warnings = _merge_text_items(stage_warnings, target_risk_reasons)
        if research_protocol_available:
            if research_protocol_review_decision in {"revise", "reject"}:
                stage_reasons = _merge_text_items(stage_reasons, research_protocol_blockers)
            stage_warnings = _merge_text_items(stage_warnings, research_protocol_warnings)
        if high_precision_available:
            if high_precision_review_decision in {"revise", "reject"}:
                stage_reasons = _merge_text_items(stage_reasons, high_precision_blockers)
            stage_warnings = _merge_text_items(stage_warnings, high_precision_warnings)
        evaluations[admission_level] = {
            "passed": len(stage_reasons) == 0 and bool(stage_result.get("passed")),
            "reasons": stage_reasons,
            "warnings": stage_warnings,
            "thresholds": dict(stage_result.get("thresholds") or {}),
            "review_context": {
                **dict(review_context or {}),
                "business_admission_decision": dict(
                    research_protocol_evaluation.get("business_admission_decision") or {}
                ),
                "benchmark_comparison": dict(research_protocol_evaluation.get("benchmark_comparison") or {}),
                "cost_sensitivity_summary": dict(
                    research_protocol_evaluation.get("cost_sensitivity_summary") or {}
                ),
                "cash_sleeve_audit": dict(research_protocol_evaluation.get("cash_sleeve_audit") or {}),
                "family_holding_bucket": dict(research_protocol_evaluation.get("family_holding_bucket") or {}),
                "objective_profile": high_precision_evaluation.get("objective_profile"),
                "precision_readiness": high_precision_evaluation.get("precision_readiness"),
                "regime_validation_summary": dict(
                    high_precision_evaluation.get("regime_validation_summary") or {}
                ),
                "cost_robustness_summary": dict(high_precision_evaluation.get("cost_robustness_summary") or {}),
                "trade_density_summary": dict(high_precision_evaluation.get("trade_density_summary") or {}),
                "event_prefilter_summary": dict(high_precision_evaluation.get("event_prefilter_summary") or {}),
                "event_anchor_summary": dict(high_precision_evaluation.get("event_anchor_summary") or {}),
                "backtest_metrics_contract_status": normalized_gate.get("backtest_metrics_contract_status"),
                "metric_source_audit": dict(admission_metric_gate.get("metric_source_audit") or {}),
            },
        }

    if research_only_due_to_trade_audit_gap:
        research_passed = bool(normalized_gate.get("passed"))
        base_reasons = list(normalized_gate.get("reasons") or [])
        base_warnings = list(normalized_gate.get("warnings") or [])
        evaluations["research"] = {
            "passed": research_passed,
            "reasons": [] if research_passed else list(base_reasons),
            "warnings": list(base_warnings),
            "thresholds": dict((evaluations.get("research") or {}).get("thresholds") or {}),
        }
        evaluations["incubation"] = {
            "passed": False,
            "reasons": _merge_text_items(
                base_reasons, ["trade_validation_audit_missing_for_incubation_admission"]
            ),
            "warnings": list(base_warnings),
            "thresholds": dict((evaluations.get("incubation") or {}).get("thresholds") or {}),
        }
        evaluations["live"] = {
            "passed": False,
            "reasons": _merge_text_items(base_reasons, ["trade_validation_audit_missing_for_live_admission"]),
            "warnings": list(base_warnings),
            "thresholds": dict((evaluations.get("live") or {}).get("thresholds") or {}),
        }
        strict_incubation_ready = False
        incubation_candidate_ready = False
        live_candidate_ready = False
        research_candidate_ready = research_passed
        if research_candidate_ready:
            admission_stage = "research"
            block_reasons = list((evaluations.get("incubation") or {}).get("reasons") or [])
        else:
            admission_stage = "rejected"
            block_reasons = list(base_reasons or (evaluations.get("incubation") or {}).get("reasons") or [])
    else:
        strict_incubation_ready = bool((evaluations.get("incubation") or {}).get("passed"))
        strict_incubation_blocked = bool((evaluations.get("incubation") or {}).get("reasons") or []) and bool(
            normalized_gate.get("passed")
        )
        incubation_candidate_ready = bool(normalized_gate.get("passed")) and not strict_incubation_blocked
        live_candidate_ready = bool(
            incubation_candidate_ready
            and not normalized_gate.get("provisional_pass")
            and (evaluations.get("live") or {}).get("passed")
        )
        research_candidate_ready = bool((evaluations.get("research") or {}).get("passed"))

        if live_candidate_ready:
            admission_stage = "live"
            block_reasons = []
        elif incubation_candidate_ready:
            admission_stage = "incubation"
            block_reasons = list((evaluations.get("live") or {}).get("reasons") or [])
        elif research_candidate_ready:
            admission_stage = "research"
            block_reasons = list((evaluations.get("incubation") or {}).get("reasons") or [])
        else:
            admission_stage = "rejected"
            block_reasons = list(
                normalized_gate.get("reasons") or (evaluations.get("incubation") or {}).get("reasons") or []
            )

    incubation_pass_mode = (
        "provisional"
        if normalized_gate.get("provisional_pass")
        else ("strict" if strict_incubation_ready and incubation_candidate_ready else "failed")
    )
    return normalize_quality_gate_result(
        {
            **normalized_gate,
            "admission_stage": admission_stage,
            "incubation_pass_mode": incubation_pass_mode,
            "research_candidate_ready": research_candidate_ready,
            "incubation_candidate_ready": incubation_candidate_ready,
            "live_candidate_ready": live_candidate_ready,
            "admission_evaluations": evaluations,
            "admission_block_reasons": block_reasons,
            "research_only_due_to_trade_audit_gap": research_only_due_to_trade_audit_gap,
            "strict_incubation_ready": strict_incubation_ready,
            "strict_incubation_blocked": bool((evaluations.get("incubation") or {}).get("reasons") or [])
            and bool(normalized_gate.get("passed")),
            "admission_review_context": dict((evaluations.get("incubation") or {}).get("review_context") or {}),
            "validation_grade": dict((evaluations.get("incubation") or {}).get("review_context") or {}).get(
                "validation_grade"
            ),
            "raw_validation_grade": dict((evaluations.get("incubation") or {}).get("review_context") or {}).get(
                "raw_validation_grade"
            ),
            "effective_validation_grade": dict(
                (evaluations.get("incubation") or {}).get("review_context") or {}
            ).get("effective_validation_grade"),
            "validation_grade_adjustment_reason": dict(
                (evaluations.get("incubation") or {}).get("review_context") or {}
            ).get("validation_grade_adjustment_reason"),
            "gate_b_review_decision": merged_gate_b_review_decision
            if (research_protocol_available or high_precision_available)
            else ("pass" if normalized_gate.get("passed") else "reject"),
            "business_admission_decision": dict(
                research_protocol_evaluation.get("business_admission_decision") or {}
            ),
            "benchmark_comparison": dict(research_protocol_evaluation.get("benchmark_comparison") or {}),
            "cost_sensitivity_summary": dict(research_protocol_evaluation.get("cost_sensitivity_summary") or {}),
            "cash_sleeve_audit": dict(research_protocol_evaluation.get("cash_sleeve_audit") or {}),
            "family_holding_bucket": dict(research_protocol_evaluation.get("family_holding_bucket") or {}),
            "objective_profile": high_precision_evaluation.get("objective_profile"),
            "precision_readiness": high_precision_evaluation.get("precision_readiness"),
            "regime_validation_summary": dict(high_precision_evaluation.get("regime_validation_summary") or {}),
            "cost_robustness_summary": dict(high_precision_evaluation.get("cost_robustness_summary") or {}),
            "trade_density_summary": dict(high_precision_evaluation.get("trade_density_summary") or {}),
            "event_prefilter_summary": dict(high_precision_evaluation.get("event_prefilter_summary") or {}),
            "event_anchor_summary": dict(high_precision_evaluation.get("event_anchor_summary") or {}),
            "backtest_metrics_contract_status": normalized_gate.get("backtest_metrics_contract_status"),
            "metric_source_audit": dict(admission_metric_gate.get("metric_source_audit") or {}),
        }
    )
