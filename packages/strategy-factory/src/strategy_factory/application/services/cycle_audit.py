"""Aggregate backtest, admission and multi-layer outcome evidence for one run."""

from __future__ import annotations

from typing import Any, Optional


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value or default)
    except Exception:
        return float(default)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value or default)
    except Exception:
        return int(default)


def _normalize_text(value: Any) -> str:
    return str(value or "").strip().lower()


def _safe_ratio(numerator: Any, denominator: Any) -> float:
    den = _safe_float(denominator)
    if den <= 0.0:
        return 0.0
    return round(_safe_float(numerator) / den, 4)


def aggregate_backtest_audit_metrics(backtest_report: Optional[dict]) -> dict[str, Any]:
    report = dict(backtest_report or {})
    summary = dict(report.get("summary") or {})
    failed_reason_counts = {
        str(key): int(value or 0)
        for key, value in dict(summary.get("failed_reason_counts") or {}).items()
        if str(key).strip()
    }
    entries = list(report.get("passed") or []) + list(report.get("failed") or [])
    contamination_warning_count = 0
    cost_audit_missing_count = 0
    event_sample_source_counts: dict[str, int] = {}
    event_study_mode_counts: dict[str, int] = {}
    primary_metrics_source_counts: dict[str, int] = {}
    for entry in entries:
        backtest_result = dict((entry or {}).get("backtest_result") or {})
        contamination = dict(backtest_result.get("contamination_summary") or {})
        validation_focus = str(backtest_result.get("validation_focus") or "").strip().lower()
        if validation_focus == "event_target_only" and (
            bool(contamination.get("representative_included")) or bool(contamination.get("mixed_layer_used"))
        ):
            contamination_warning_count += 1
        if not backtest_result.get("cost_assumptions") or not backtest_result.get("position_assumption"):
            cost_audit_missing_count += 1
        event_window_metrics = dict(backtest_result.get("event_window_metrics") or {})
        event_sample_source = str(event_window_metrics.get("event_sample_source") or "").strip().lower()
        if event_sample_source:
            event_sample_source_counts[event_sample_source] = (
                event_sample_source_counts.get(event_sample_source, 0) + 1
            )
        event_study_mode = str(event_window_metrics.get("event_study_mode") or "").strip().lower()
        if event_study_mode:
            event_study_mode_counts[event_study_mode] = event_study_mode_counts.get(event_study_mode, 0) + 1
        primary_layer = str(backtest_result.get("primary_validation_layer") or "").strip().lower()
        layer_results = dict(backtest_result.get("layer_results") or {})
        primary_metrics_source = (
            str(dict(layer_results.get(primary_layer) or {}).get("metrics_source") or "").strip().lower()
        )
        if primary_metrics_source:
            primary_metrics_source_counts[primary_metrics_source] = (
                primary_metrics_source_counts.get(primary_metrics_source, 0) + 1
            )
    return {
        "event_window_contamination_warning_count": contamination_warning_count,
        "cost_audit_missing_count": cost_audit_missing_count,
        "gate_2_portfolio_engine_required_count": int(failed_reason_counts.get("portfolio_engine_required") or 0),
        "gate_2_event_audit_incomplete_count": int(failed_reason_counts.get("event_audit_incomplete") or 0),
        "gate_2_event_samples_required_count": int(failed_reason_counts.get("event_samples_required") or 0),
        "gate_2_event_sample_source_counts": event_sample_source_counts,
        "gate_2_event_study_mode_counts": event_study_mode_counts,
        "gate_2_primary_metrics_source_counts": primary_metrics_source_counts,
        "gate_2_event_sample_source_auto_context_minimal_count": int(
            event_sample_source_counts.get("auto_context_minimal") or 0
        ),
    }


def aggregate_submission_audit_metrics(submit_result: Optional[dict]) -> dict[str, Any]:
    payload = dict(submit_result or {})
    strategies = list(payload.get("strategies") or [])
    attempt_adjusted_gate_failed = 0
    attempt_penalties: list[float] = []
    refresh_metrics_only_count = 0
    spawn_revision_from_existing_count = 0
    constraint_violation_count = 0
    intersection_ratios: list[float] = []
    universe_expansion_count = 0
    preference_mismatch_warning_count = 0
    deflated_sharpe_values: list[float] = []
    formal_deflated_sharpe_values: list[float] = []
    high_pbo_proxy_count = 0
    high_pbo_count = 0
    formal_multiple_testing_count = 0
    weak_white_reality_check_count = 0
    weak_hansen_spa_count = 0
    incubation_readiness_values: list[float] = []
    formal_incubation_count = 0
    observe_incubation_count = 0
    deferred_budget_queue_count = 0
    live_ready_review_count = 0
    direct_trade_candidate_count = 0
    paper_account_bound_count = 0
    runtime_review_count = 0
    promotion_review_count = 0
    promotion_review_status_counts: dict[str, int] = {}
    gate_protocol_counts: dict[str, int] = {}
    alignment_contract_violation_counts: dict[str, int] = {}
    constraint_violation_reason_counts: dict[str, int] = {}
    target_expansion_source_counts: dict[str, int] = {}
    refresh_decision_basis_counts: dict[str, int] = {}
    revision_trigger_reason_counts: dict[str, int] = {}
    generator_precompile_reject_reason_counts: dict[str, int] = {}
    contract_reject_reason_counts: dict[str, int] = {}
    feedback_control_mode_counts: dict[str, int] = {}
    feedback_target_pool_control_mode_counts: dict[str, int] = {}
    feedback_holding_bucket_control_mode_counts: dict[str, int] = {}
    feedback_generator_mode_control_mode_counts: dict[str, int] = {}
    trade_validation_audit_missing_count = 0
    gate_3_event_audit_incomplete_count = 0
    gate_3_event_sample_source_auto_context_minimal_count = 0
    gate_3_supplemental_statistical_gate_count = 0
    feedback_controlled_count = 0
    feedback_cooldown_count = 0
    feedback_suppressed_count = 0
    feedback_freeze_count = 0
    feedback_target_pool_freeze_count = 0
    feedback_generator_mode_freeze_count = 0
    tested_object_hash_changed_count = 0
    existing_identity_available_count = 0
    existing_tested_object_available_count = 0
    generator_mode_metrics: dict[str, dict[str, int]] = {}

    def _normalized_text(value: Any) -> str:
        return str(value or "").strip().lower()

    def _generator_mode_value(record: dict[str, Any]) -> str:
        provenance = dict(record.get("candidate_provenance") or {})
        strategy_profile = dict(record.get("strategy_profile") or {})
        return (
            _normalized_text(record.get("generator_mode"))
            or _normalized_text(record.get("generator_type"))
            or _normalized_text(provenance.get("generator_mode"))
            or _normalized_text(provenance.get("generator_type"))
            or _normalized_text(strategy_profile.get("generator_mode"))
            or "unknown"
        )

    def _ensure_mode_bucket(mode: str) -> dict[str, int]:
        return generator_mode_metrics.setdefault(
            mode,
            {
                "strategy_count": 0,
                "created_total_count": 0,
                "refresh_metrics_only_count": 0,
                "spawn_revision_from_existing_count": 0,
                "tested_object_hash_changed_count": 0,
            },
        )

    for item in strategies:
        summary = dict(item or {})
        generator_mode = _generator_mode_value(summary)
        mode_bucket = _ensure_mode_bucket(generator_mode)
        mode_bucket["strategy_count"] += 1
        gate = dict(summary.get("gate_3") or {})
        gate_protocol = str(gate.get("gate_protocol") or "").strip().lower()
        if gate_protocol:
            gate_protocol_counts[gate_protocol] = gate_protocol_counts.get(gate_protocol, 0) + 1
        attempt_adjustment = dict(gate.get("attempt_adjustment") or {})
        penalty = _safe_float(attempt_adjustment.get("penalty"))
        if penalty > 0:
            attempt_penalties.append(penalty)
            if not gate.get("passed"):
                attempt_adjusted_gate_failed += 1
        deflated_proxy = gate.get("deflated_sharpe_proxy")
        if deflated_proxy is not None:
            deflated_sharpe_values.append(_safe_float(deflated_proxy))
        deflated_formal = gate.get("deflated_sharpe_ratio")
        if deflated_formal is not None:
            formal_deflated_sharpe_values.append(_safe_float(deflated_formal))
        if _safe_float(gate.get("pbo_proxy")) > 0.55:
            high_pbo_proxy_count += 1
        if str(gate.get("multiple_testing_mode") or "").strip().lower() == "formal_runtime":
            formal_multiple_testing_count += 1
        pbo_effective = gate.get("pbo")
        if pbo_effective is None:
            pbo_effective = gate.get("pbo_proxy")
        if _safe_float(pbo_effective) > 0.55:
            high_pbo_count += 1
        white_effective = gate.get("white_reality_check_pvalue")
        if white_effective is None:
            white_effective = gate.get("reality_check_pvalue_proxy")
        if _safe_float(white_effective) > 0.2:
            weak_white_reality_check_count += 1
        spa_effective = gate.get("hansen_spa_pvalue")
        if spa_effective is None:
            spa_effective = gate.get("spa_pvalue_proxy")
        if _safe_float(spa_effective) > 0.2:
            weak_hansen_spa_count += 1

        constraint_check = dict(summary.get("constraint_check") or {})
        constraint_violation = str(constraint_check.get("constraint_violation") or "").strip().lower()
        if constraint_violation:
            constraint_violation_count += 1
            constraint_violation_reason_counts[constraint_violation] = (
                constraint_violation_reason_counts.get(constraint_violation, 0) + 1
            )
        if constraint_check.get("expansion_applied"):
            universe_expansion_count += 1
        expansion_source = str(constraint_check.get("expansion_source") or "").strip().lower()
        if expansion_source:
            target_expansion_source_counts[expansion_source] = (
                target_expansion_source_counts.get(expansion_source, 0) + 1
            )
        alignment_contract_violation = str(constraint_check.get("alignment_contract_violation") or "").strip().lower()
        if alignment_contract_violation:
            alignment_contract_violation_counts[alignment_contract_violation] = (
                alignment_contract_violation_counts.get(alignment_contract_violation, 0) + 1
            )
        intersection_ratio = constraint_check.get("intersection_ratio")
        if intersection_ratio is not None:
            intersection_ratios.append(_safe_float(intersection_ratio))
        if any("preference" in str(code or "").lower() for code in list(summary.get("warning_codes") or [])):
            preference_mismatch_warning_count += 1
        readiness_score = summary.get("incubation_readiness_score")
        if readiness_score is not None:
            incubation_readiness_values.append(_safe_float(readiness_score))
        track = str(summary.get("incubation_budget_track") or "").strip().lower()
        if summary.get("passed"):
            if track == "formal_incubation":
                formal_incubation_count += 1
            elif track == "observe_incubation":
                observe_incubation_count += 1
            elif track == "deferred_budget_queue":
                deferred_budget_queue_count += 1
        if bool(summary.get("direct_trade_candidate")):
            direct_trade_candidate_count += 1
        submission_lane = str(summary.get("submission_lane") or "").strip().lower()
        if submission_lane == "live_ready_review":
            live_ready_review_count += 1
        if summary.get("paper_account_id") or summary.get("incubation_account_id"):
            paper_account_bound_count += 1
        if str(summary.get("runtime_control_mode") or "").strip():
            runtime_review_count += 1
        promotion_review_status = str(summary.get("promotion_review_status") or "").strip().lower()
        if summary.get("promotion_review_id") or promotion_review_status:
            promotion_review_count += 1
        if promotion_review_status:
            promotion_review_status_counts[promotion_review_status] = (
                promotion_review_status_counts.get(promotion_review_status, 0) + 1
            )
        if bool(gate.get("trade_validation_audit_missing")):
            trade_validation_audit_missing_count += 1
        if bool(gate.get("event_audit_incomplete")):
            gate_3_event_audit_incomplete_count += 1
        if str(gate.get("event_sample_source") or "").strip().lower() == "auto_context_minimal":
            gate_3_event_sample_source_auto_context_minimal_count += 1
        if gate.get("supplemental_statistical_gate") not in (None, "", [], {}):
            gate_3_supplemental_statistical_gate_count += 1

        refresh_decision_basis = (
            str(
                summary.get("refresh_decision_basis")
                or dict(summary.get("dedup_result") or {}).get("refresh_decision_basis")
                or ""
            )
            .strip()
            .lower()
        )
        if refresh_decision_basis:
            refresh_decision_basis_counts[refresh_decision_basis] = (
                refresh_decision_basis_counts.get(refresh_decision_basis, 0) + 1
            )
        revision_trigger_reason = (
            str(
                summary.get("revision_trigger_reason")
                or dict(summary.get("dedup_result") or {}).get("revision_trigger_reason")
                or ""
            )
            .strip()
            .lower()
        )
        if revision_trigger_reason:
            revision_trigger_reason_counts[revision_trigger_reason] = (
                revision_trigger_reason_counts.get(revision_trigger_reason, 0) + 1
            )
        if bool(summary.get("tested_object_hash_changed", summary.get("tested_object_changed"))):
            tested_object_hash_changed_count += 1
            mode_bucket["tested_object_hash_changed_count"] += 1
        if bool(summary.get("existing_identity_available")):
            existing_identity_available_count += 1
        if bool(summary.get("existing_tested_object_available")):
            existing_tested_object_available_count += 1
        if bool(summary.get("created_total")):
            mode_bucket["created_total_count"] += 1
        generator_precompile_reject_reason = (
            str(summary.get("generator_precompile_reject_reason") or "").strip().lower()
        )
        if generator_precompile_reject_reason:
            generator_precompile_reject_reason_counts[generator_precompile_reject_reason] = (
                generator_precompile_reject_reason_counts.get(generator_precompile_reject_reason, 0) + 1
            )
        for reason in list(summary.get("contract_reject_reasons") or []):
            normalized_reason = str(reason or "").strip().lower()
            if normalized_reason:
                contract_reject_reason_counts[normalized_reason] = (
                    contract_reject_reason_counts.get(normalized_reason, 0) + 1
                )

        incubation_budget = dict(summary.get("incubation_budget") or {})
        feedback_metrics = dict(incubation_budget.get("feedback_metrics") or {})
        feedback_control_mode = (
            str(summary.get("feedback_control_mode") or feedback_metrics.get("control_mode") or "").strip().lower()
        )
        if feedback_control_mode:
            feedback_control_mode_counts[feedback_control_mode] = (
                feedback_control_mode_counts.get(feedback_control_mode, 0) + 1
            )
            if feedback_control_mode != "normal":
                feedback_controlled_count += 1
            if feedback_control_mode == "cooldown":
                feedback_cooldown_count += 1
            elif feedback_control_mode == "suppress":
                feedback_suppressed_count += 1
            elif feedback_control_mode == "freeze":
                feedback_freeze_count += 1
        feedback_target_pool_control_mode = (
            str(
                summary.get("feedback_target_pool_control_mode")
                or feedback_metrics.get("target_pool_control_mode")
                or ""
            )
            .strip()
            .lower()
        )
        if feedback_target_pool_control_mode:
            feedback_target_pool_control_mode_counts[feedback_target_pool_control_mode] = (
                feedback_target_pool_control_mode_counts.get(feedback_target_pool_control_mode, 0) + 1
            )
        feedback_holding_bucket_control_mode = (
            str(
                summary.get("feedback_holding_bucket_control_mode")
                or feedback_metrics.get("holding_bucket_control_mode")
                or ""
            )
            .strip()
            .lower()
        )
        if feedback_holding_bucket_control_mode:
            feedback_holding_bucket_control_mode_counts[feedback_holding_bucket_control_mode] = (
                feedback_holding_bucket_control_mode_counts.get(
                    feedback_holding_bucket_control_mode,
                    0,
                )
                + 1
            )
        feedback_generator_mode_control_mode = (
            str(
                summary.get("feedback_generator_mode_control_mode")
                or feedback_metrics.get("generator_mode_control_mode")
                or ""
            )
            .strip()
            .lower()
        )
        if feedback_generator_mode_control_mode:
            feedback_generator_mode_control_mode_counts[feedback_generator_mode_control_mode] = (
                feedback_generator_mode_control_mode_counts.get(feedback_generator_mode_control_mode, 0) + 1
            )
        if bool(feedback_metrics.get("target_pool_freeze_active")):
            feedback_target_pool_freeze_count += 1
        if bool(feedback_metrics.get("generator_mode_freeze_active")):
            feedback_generator_mode_freeze_count += 1

        refresh_mode = (
            str(summary.get("refresh_mode") or dict(summary.get("dedup_result") or {}).get("refresh_mode") or "")
            .strip()
            .lower()
        )
        if refresh_mode == "refresh_metrics_only":
            refresh_metrics_only_count += 1
            mode_bucket["refresh_metrics_only_count"] += 1
        elif refresh_mode == "spawn_revision_from_existing":
            spawn_revision_from_existing_count += 1
            mode_bucket["spawn_revision_from_existing_count"] += 1

    generator_mode_submission_metrics = {
        mode: {
            **dict(bucket or {}),
            "refresh_absorption_ratio": round(
                _safe_float((bucket or {}).get("refresh_metrics_only_count"))
                / max(1, int((bucket or {}).get("strategy_count") or 0)),
                4,
            ),
            "revision_creation_ratio": round(
                _safe_float((bucket or {}).get("spawn_revision_from_existing_count"))
                / max(1, int((bucket or {}).get("created_total_count") or 0)),
                4,
            ),
        }
        for mode, bucket in generator_mode_metrics.items()
    }

    return {
        "constraint_violation_count": constraint_violation_count,
        "target_symbol_intersection_ratio_avg": round(sum(intersection_ratios) / len(intersection_ratios), 4)
        if intersection_ratios
        else 0.0,
        "universe_expansion_count": universe_expansion_count,
        "preference_mismatch_warning_count": preference_mismatch_warning_count,
        "attempt_adjusted_gate_failed": attempt_adjusted_gate_failed,
        "attempt_adjusted_score_avg": round(sum(attempt_penalties) / len(attempt_penalties), 4)
        if attempt_penalties
        else 0.0,
        "deflated_sharpe_proxy_avg": round(sum(deflated_sharpe_values) / len(deflated_sharpe_values), 4)
        if deflated_sharpe_values
        else 0.0,
        "deflated_sharpe_ratio_avg": round(sum(formal_deflated_sharpe_values) / len(formal_deflated_sharpe_values), 4)
        if formal_deflated_sharpe_values
        else 0.0,
        "high_pbo_proxy_count": high_pbo_proxy_count,
        "high_pbo_count": high_pbo_count,
        "formal_multiple_testing_count": formal_multiple_testing_count,
        "weak_white_reality_check_count": weak_white_reality_check_count,
        "weak_hansen_spa_count": weak_hansen_spa_count,
        "avg_incubation_readiness_score": round(
            sum(incubation_readiness_values) / len(incubation_readiness_values),
            4,
        )
        if incubation_readiness_values
        else 0.0,
        "formal_incubation_count": formal_incubation_count,
        "observe_incubation_count": observe_incubation_count,
        "deferred_budget_queue_count": deferred_budget_queue_count,
        "live_ready_review_count": live_ready_review_count,
        "direct_trade_candidate_count": direct_trade_candidate_count,
        "paper_account_bound_count": paper_account_bound_count,
        "runtime_review_count": runtime_review_count,
        "promotion_review_count": promotion_review_count,
        "promotion_review_status_counts": promotion_review_status_counts,
        "refresh_metrics_only_count": refresh_metrics_only_count,
        "spawn_revision_from_existing_count": spawn_revision_from_existing_count,
        "revision_creation_ratio": round(
            _safe_float(spawn_revision_from_existing_count) / max(1, int(payload.get("created_total") or 0)),
            4,
        ),
        "refresh_absorption_ratio": round(
            _safe_float(refresh_metrics_only_count) / max(1, len(strategies)),
            4,
        ),
        "gate_3_gate_protocol_counts": gate_protocol_counts,
        "gate_3_trade_validation_audit_missing_count": trade_validation_audit_missing_count,
        "gate_3_statistical_fallback_research_only_count": int(
            gate_protocol_counts.get("trade_rule_validation:statistical_fallback_research_only") or 0
        )
        + int(gate_protocol_counts.get("event_trade_validation:statistical_fallback_research_only") or 0),
        "gate_3_hard_fail_missing_trade_audit_count": int(
            gate_protocol_counts.get("trade_rule_validation:hard_fail_missing_trade_audit") or 0
        )
        + int(gate_protocol_counts.get("event_trade_validation:hard_fail_missing_trade_audit") or 0),
        "gate_3_trade_primary_with_supplemental_audit_count": int(
            gate_protocol_counts.get("trade_rule_validation:trade_primary_with_supplemental_audit") or 0
        )
        + int(gate_protocol_counts.get("event_trade_validation:trade_primary_with_supplemental_audit") or 0),
        "gate_3_event_audit_incomplete_count": gate_3_event_audit_incomplete_count,
        "gate_3_event_sample_source_auto_context_minimal_count": gate_3_event_sample_source_auto_context_minimal_count,
        "gate_3_supplemental_statistical_gate_count": gate_3_supplemental_statistical_gate_count,
        "refresh_decision_basis_counts": refresh_decision_basis_counts,
        "revision_trigger_reason_counts": revision_trigger_reason_counts,
        "tested_object_hash_changed_count": tested_object_hash_changed_count,
        "existing_identity_available_count": existing_identity_available_count,
        "existing_tested_object_available_count": existing_tested_object_available_count,
        "target_alignment_violation_counts": alignment_contract_violation_counts,
        "generator_precompile_reject_reason_counts": generator_precompile_reject_reason_counts,
        "contract_reject_reason_counts": contract_reject_reason_counts,
        "constraint_violation_reason_counts": constraint_violation_reason_counts,
        "target_expansion_source_counts": target_expansion_source_counts,
        "feedback_control_mode_counts": feedback_control_mode_counts,
        "feedback_target_pool_control_mode_counts": feedback_target_pool_control_mode_counts,
        "feedback_holding_bucket_control_mode_counts": (feedback_holding_bucket_control_mode_counts),
        "feedback_generator_mode_control_mode_counts": feedback_generator_mode_control_mode_counts,
        "feedback_controlled_count": feedback_controlled_count,
        "feedback_cooldown_count": feedback_cooldown_count,
        "feedback_suppressed_count": feedback_suppressed_count,
        "feedback_freeze_count": feedback_freeze_count,
        "feedback_target_pool_freeze_count": feedback_target_pool_freeze_count,
        "feedback_generator_mode_freeze_count": feedback_generator_mode_freeze_count,
        "generator_mode_submission_metrics": generator_mode_submission_metrics,
    }


def build_layered_run_summary(
    summary: Optional[dict[str, Any]],
    submit_result: Optional[dict],
) -> dict[str, Any]:
    base = dict(summary or {})
    strategies = list((submit_result or {}).get("strategies") or [])
    submission_lane_counts: dict[str, int] = {}
    submission_action_type_counts: dict[str, int] = {}
    strategy_status_counts: dict[str, int] = {}
    live_candidate_ready_count = 0
    live_review_ready_count = 0

    def _normalized_text(value: Any) -> str:
        return str(value or "").strip().lower()

    def _count_value(bucket: dict[str, int], value: Any) -> None:
        key = _normalized_text(value)
        if not key:
            return
        bucket[key] = bucket.get(key, 0) + 1

    def _family_value(record: dict[str, Any]) -> str:
        provenance = dict(record.get("candidate_provenance") or {})
        return _normalized_text(
            record.get("candidate_family_id")
            or provenance.get("candidate_family_id")
            or record.get("candidate_family")
            or provenance.get("candidate_family")
            or record.get("strategy_type")
        )

    def _task_source_value(record: dict[str, Any]) -> str:
        research_task = dict(record.get("research_task") or {})
        return _normalized_text(research_task.get("task_source") or record.get("task_source"))

    def _generator_value(record: dict[str, Any]) -> str:
        provenance = dict(record.get("candidate_provenance") or {})
        return _normalized_text(
            record.get("generator_type")
            or record.get("generator_mode")
            or provenance.get("generator_mode")
            or provenance.get("generator_type")
        )

    def _refresh_mode_value(record: dict[str, Any]) -> str:
        return _normalized_text(
            record.get("refresh_mode") or dict(record.get("dedup_result") or {}).get("refresh_mode")
        )

    def _source_mix(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
        generator_counts: dict[str, int] = {}
        task_source_counts: dict[str, int] = {}
        lane_counts: dict[str, int] = {}
        for record in records:
            _count_value(generator_counts, _generator_value(record))
            _count_value(task_source_counts, _task_source_value(record))
            _count_value(lane_counts, record.get("submission_lane"))
        return {
            "generator_type_counts": generator_counts,
            "task_source_counts": task_source_counts,
            "submission_lane_counts": lane_counts,
        }

    def _family_mix(records: list[dict[str, Any]]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in records:
            _count_value(counts, _family_value(record))
        return counts

    def _refresh_ratio(records: list[dict[str, Any]]) -> dict[str, Any]:
        mode_counts: dict[str, int] = {}
        for record in records:
            _count_value(mode_counts, _refresh_mode_value(record))
        refresh_count = sum(count for key, count in mode_counts.items() if key)
        denominator = len(records)
        return {
            "count": refresh_count,
            "denominator": denominator,
            "ratio": round(refresh_count / denominator, 4) if denominator else 0.0,
            "mode_counts": mode_counts,
        }

    def _promotion_ratio(numerator: int, denominator: int) -> dict[str, Any]:
        return {
            "count": int(numerator),
            "denominator": int(denominator),
            "ratio": round(float(numerator) / float(denominator), 4) if denominator else 0.0,
        }

    for item in strategies:
        record = dict(item or {})
        if bool(record.get("live_candidate_ready")):
            live_candidate_ready_count += 1
        if bool(record.get("live_review_ready")):
            live_review_ready_count += 1
        submission_lane = str(record.get("submission_lane") or "").strip().lower()
        if submission_lane:
            submission_lane_counts[submission_lane] = submission_lane_counts.get(submission_lane, 0) + 1
        submission_action_type = str(record.get("submission_action_type") or "").strip().lower()
        if submission_action_type:
            submission_action_type_counts[submission_action_type] = (
                submission_action_type_counts.get(submission_action_type, 0) + 1
            )
        status = str(record.get("status") or record.get("final_status") or "").strip().lower()
        if status:
            strategy_status_counts[status] = strategy_status_counts.get(status, 0) + 1

    research_records = [dict(item or {}) for item in strategies]
    incubation_records = [dict(item or {}) for item in strategies]
    live_ready_records = [
        dict(item or {})
        for item in strategies
        if bool((item or {}).get("live_candidate_ready"))
        or bool((item or {}).get("live_review_ready"))
        or bool((item or {}).get("direct_trade_candidate"))
        or bool((item or {}).get("promotion_review_id"))
        or bool((item or {}).get("paper_account_id"))
        or _normalized_text((item or {}).get("submission_lane")) == "live_ready_review"
    ]

    return {
        "research_summary": {
            "runtime_enabled": bool(base.get("runtime_enabled", True)),
            "event_runtime_mode": base.get("event_runtime_mode"),
            "research_plane_contract_version": base.get("research_plane_contract_version"),
            "research_artifact_contract_version": base.get("research_artifact_contract_version"),
            "task_artifact_contract_version": base.get("research_task_artifact_contract_version"),
            "candidate_artifact_contract_version": base.get("research_candidate_artifact_contract_version"),
            "evidence_artifact_contract_version": base.get("research_evidence_artifact_contract_version"),
            "task_contract_observed": bool(base.get("research_task_artifact_available")),
            "candidate_contract_observed": bool(base.get("research_candidate_artifact_available")),
            "evidence_contract_observed": bool(base.get("research_evidence_artifact_available")),
            "readiness_score": base.get("factory_readiness_score"),
            "readiness_can_proceed": bool(base.get("factory_readiness_can_proceed", True)),
            "factor_source_mode": base.get("factor_source_mode"),
            "factor_llm_provider_health_status": base.get("factor_llm_provider_health_status"),
            "factor_llm_provider_ready": bool(base.get("factor_llm_provider_ready")),
            "governed_candidate_pool_active": bool(base.get("governed_candidate_pool_active")),
            "governed_candidate_pool_runtime_state": base.get("governed_candidate_pool_runtime_state"),
            "governed_candidate_pool_mode": base.get("governed_candidate_pool_mode"),
            "governed_candidate_pool_provisional": bool(base.get("governed_candidate_pool_provisional")),
            "spawned_candidate_count": int(base.get("candidates_spawned") or 0),
            "autonomy_generated_count": int(base.get("autonomy_generated") or 0),
            "autonomy_task_count": int(base.get("autonomy_task_count") or 0),
            "research_task_count": int(base.get("research_task_count") or 0),
            "research_candidate_count": int(base.get("research_candidate_count") or 0),
            "candidate_origin_counts": dict(base.get("research_candidate_origin_counts") or {}),
            "local_rule_candidate_count": int(base.get("research_local_rule_candidate_count") or 0),
            "external_autonomy_candidate_count": int(base.get("research_external_autonomy_candidate_count") or 0),
            "governed_candidate_activation_count": int(base.get("research_governed_candidate_activation_count") or 0),
            "research_experiment_count": int(base.get("research_experiment_count") or 0),
            "research_task_evidence_count": int(base.get("research_task_evidence_count") or 0),
            "task_origin_counts": dict(base.get("research_task_origin_counts") or {}),
            "governed_candidate_activation_task_count": int(
                base.get("research_governed_candidate_activation_task_count") or 0
            ),
            "snapshot_task_count": int(base.get("snapshot_task_count") or 0),
            "bulk_stock_task_count": int(base.get("bulk_stock_task_count") or 0),
            "gate_0_passed": int(base.get("gate_0_passed") or 0),
            "pre_gate_passed": int(base.get("pre_gate_passed") or 0),
            "gate_1_passed": int(base.get("gate_1_passed") or 0),
            "gate_2_input": int(base.get("gate_2_input") or 0),
            "gate_2_passed": int(base.get("gate_2_passed") or 0),
            "gate_2_failed": int(base.get("candidates_failed_backtest") or 0),
            "source_mix": _source_mix(research_records),
            "family_mix": _family_mix(research_records),
            "gate_hit": {
                "gate_0_passed": int(base.get("gate_0_passed") or 0),
                "pre_gate_passed": int(base.get("pre_gate_passed") or 0),
                "gate_1_passed": int(base.get("gate_1_passed") or 0),
                "gate_2_input": int(base.get("gate_2_input") or 0),
                "gate_2_passed": int(base.get("gate_2_passed") or 0),
                "gate_2_failed": int(base.get("candidates_failed_backtest") or 0),
            },
            "refresh_ratio": _refresh_ratio(research_records),
            "promotion_ratio": _promotion_ratio(
                live_candidate_ready_count,
                len(research_records),
            ),
        },
        "feedback_summary": {
            "lifecycle_feedback_input_contract_version": base.get("lifecycle_feedback_input_contract_version"),
            "lifecycle_feedback_input_observed": bool(base.get("lifecycle_feedback_input_available")),
            "feedback_available": bool(base.get("budget_feedback_available")),
            "family_count": int(base.get("budget_feedback_family_count") or 0),
            "strategy_count": int(base.get("budget_feedback_strategy_count") or 0),
            "target_pool_scope_count": int(base.get("budget_feedback_target_pool_scope_count") or 0),
            "generator_mode_scope_count": int(base.get("budget_feedback_generator_mode_scope_count") or 0),
            "runtime_alert_count": int(base.get("budget_feedback_runtime_alert_count") or 0),
            "runtime_risk_event_count": int(base.get("budget_feedback_runtime_risk_event_count") or 0),
            "promotion_review_count": int(base.get("budget_feedback_promotion_review_count") or 0),
            "promotion_review_status_counts": dict(base.get("budget_feedback_promotion_review_status_counts") or {}),
            "paper_hit_ratio": float(base.get("budget_feedback_paper_hit_ratio") or 0.5),
            "paper_skill_lcb": float(base.get("budget_feedback_paper_skill_lcb") or 0.0),
            "paper_recent_skill_lcb": float(base.get("budget_feedback_paper_recent_skill_lcb") or 0.0),
            "paper_stability_gap": float(base.get("budget_feedback_paper_stability_gap") or 0.0),
            "paper_coverage_ratio": float(base.get("budget_feedback_paper_coverage_ratio") or 1.0),
            "execution_conversion_efficiency": (
                float(base.get("budget_feedback_execution_conversion_efficiency"))
                if base.get("budget_feedback_execution_conversion_efficiency") is not None
                else None
            ),
            "execution_conversion_efficiency_observed_count": int(
                base.get("budget_feedback_execution_conversion_efficiency_observed_count") or 0
            ),
            "legacy_control_mode_counts": dict(base.get("budget_feedback_legacy_control_mode_counts") or {}),
            "skill_control_mode_counts": dict(base.get("budget_feedback_skill_control_mode_counts") or {}),
            "budget_action_counts": dict(base.get("budget_feedback_action_counts") or {}),
            "dual_axis_action_family_count": int(base.get("budget_feedback_dual_axis_action_family_count") or 0),
            "execution_optimization_queue_count": int(
                base.get("budget_feedback_execution_optimization_queue_count") or 0
            ),
            "small_budget_observe_count": int(base.get("budget_feedback_small_budget_observe_count") or 0),
            "prioritize_scale_count": int(base.get("budget_feedback_prioritize_scale_count") or 0),
            "cool_or_freeze_count": int(base.get("budget_feedback_cool_or_freeze_count") or 0),
            "retain_family_reduce_budget_count": int(
                base.get("budget_feedback_retain_family_reduce_budget_count") or 0
            ),
            "signal_count_total": int(base.get("budget_feedback_signal_count_total") or 0),
            "zero_signal_strategy_count": int(base.get("budget_feedback_zero_signal_strategy_count") or 0),
            "zero_signal_ratio": float(base.get("budget_feedback_zero_signal_ratio") or 0.0),
            "low_signal_strategy_count": int(base.get("budget_feedback_low_signal_strategy_count") or 0),
            "low_signal_ratio": float(base.get("budget_feedback_low_signal_ratio") or 0.0),
            "observed_forward_window_count": int(base.get("budget_feedback_observed_forward_window_count") or 0),
            "missing_forward_window_count": int(base.get("budget_feedback_missing_forward_window_count") or 0),
            "expected_forward_window_count": int(base.get("budget_feedback_expected_forward_window_count") or 0),
            "forward_window_coverage_ratio": float(base.get("budget_feedback_forward_window_coverage_ratio") or 1.0),
            "promotion_ready_count": int(base.get("budget_feedback_promotion_ready_count") or 0),
            "promotion_ready_ratio": float(base.get("budget_feedback_promotion_ready_ratio") or 1.0),
            "promotion_review_coverage_ratio": float(
                base.get("budget_feedback_promotion_review_coverage_ratio") or 1.0
            ),
            "evidence_debt_strategy_count": int(base.get("budget_feedback_evidence_debt_strategy_count") or 0),
            "evidence_debt_ratio": float(base.get("budget_feedback_evidence_debt_ratio") or 0.0),
            "blocked_task_count": int(base.get("blocked_feedback_task_count") or 0),
            "planned_cooldown_task_count": int(base.get("planned_feedback_cooldown_task_count") or 0),
            "planned_control_mode_counts": dict(base.get("planned_feedback_control_mode_counts") or {}),
            "planned_legacy_control_mode_counts": dict(
                base.get("planned_feedback_legacy_control_mode_counts")
                or base.get("planned_feedback_control_mode_counts")
                or {}
            ),
            "planned_skill_control_mode_counts": dict(base.get("planned_feedback_skill_control_mode_counts") or {}),
            "planned_target_pool_control_mode_counts": dict(
                base.get("planned_feedback_target_pool_control_mode_counts") or {}
            ),
            "planned_holding_bucket_control_mode_counts": dict(
                base.get("planned_feedback_holding_bucket_control_mode_counts") or {}
            ),
            "planned_generator_mode_control_mode_counts": dict(
                base.get("planned_feedback_generator_mode_control_mode_counts") or {}
            ),
            "planned_skill_target_pool_control_mode_counts": dict(
                base.get("planned_feedback_skill_target_pool_control_mode_counts") or {}
            ),
            "planned_skill_holding_bucket_control_mode_counts": dict(
                base.get("planned_feedback_skill_holding_bucket_control_mode_counts") or {}
            ),
            "planned_skill_generator_mode_control_mode_counts": dict(
                base.get("planned_feedback_skill_generator_mode_control_mode_counts") or {}
            ),
            "selected_control_mode_counts": dict(base.get("selected_feedback_control_mode_counts") or {}),
            "selected_legacy_control_mode_counts": dict(
                base.get("selected_feedback_legacy_control_mode_counts")
                or base.get("selected_feedback_control_mode_counts")
                or {}
            ),
            "selected_skill_control_mode_counts": dict(base.get("selected_feedback_skill_control_mode_counts") or {}),
            "selected_target_pool_control_mode_counts": dict(
                base.get("selected_feedback_target_pool_control_mode_counts") or {}
            ),
            "selected_holding_bucket_control_mode_counts": dict(
                base.get("selected_feedback_holding_bucket_control_mode_counts") or {}
            ),
            "selected_generator_mode_control_mode_counts": dict(
                base.get("selected_feedback_generator_mode_control_mode_counts") or {}
            ),
            "selected_skill_target_pool_control_mode_counts": dict(
                base.get("selected_feedback_skill_target_pool_control_mode_counts") or {}
            ),
            "selected_skill_holding_bucket_control_mode_counts": dict(
                base.get("selected_feedback_skill_holding_bucket_control_mode_counts") or {}
            ),
            "selected_skill_generator_mode_control_mode_counts": dict(
                base.get("selected_feedback_skill_generator_mode_control_mode_counts") or {}
            ),
            "submission_control_mode_counts": dict(base.get("feedback_control_mode_counts") or {}),
            "submission_legacy_control_mode_counts": dict(
                base.get("feedback_legacy_control_mode_counts") or base.get("feedback_control_mode_counts") or {}
            ),
            "submission_skill_control_mode_counts": dict(base.get("feedback_skill_control_mode_counts") or {}),
            "submission_target_pool_control_mode_counts": dict(
                base.get("feedback_target_pool_control_mode_counts") or {}
            ),
            "submission_holding_bucket_control_mode_counts": dict(
                base.get("feedback_holding_bucket_control_mode_counts") or {}
            ),
            "submission_generator_mode_control_mode_counts": dict(
                base.get("feedback_generator_mode_control_mode_counts") or {}
            ),
            "submission_skill_target_pool_control_mode_counts": dict(
                base.get("feedback_skill_target_pool_control_mode_counts") or {}
            ),
            "submission_skill_holding_bucket_control_mode_counts": dict(
                base.get("feedback_skill_holding_bucket_control_mode_counts") or {}
            ),
            "submission_skill_generator_mode_control_mode_counts": dict(
                base.get("feedback_skill_generator_mode_control_mode_counts") or {}
            ),
            "suppressed_families": list(base.get("suppressed_families") or []),
            "suppressed_target_pools": list(base.get("suppressed_target_pools") or []),
            "suppressed_generator_modes": list(base.get("suppressed_generator_modes") or []),
        },
        "incubation_summary": {
            "candidates_after_dedup": int(base.get("candidates_after_dedup") or 0),
            "gate_3_input": int(base.get("gate_3_input") or 0),
            "gate_3_passed": int(base.get("gate_3_passed") or 0),
            "gate_3_failed": int(base.get("gate_3_failed") or 0),
            "submitted_count": int(base.get("submitted") or 0),
            "created_strategy_pool_count": int(base.get("created_strategy_pool") or 0),
            "created_audit_only_count": int(base.get("created_audit_only") or 0),
            "formal_incubation_count": int(base.get("formal_incubation_count") or 0),
            "observe_incubation_count": int(base.get("observe_incubation_count") or 0),
            "deferred_budget_queue_count": int(base.get("deferred_budget_queue_count") or 0),
            "refresh_metrics_only_count": int(base.get("refresh_metrics_only_count") or 0),
            "spawn_revision_from_existing_count": int(base.get("spawn_revision_from_existing_count") or 0),
            "revision_creation_ratio": _safe_float(base.get("revision_creation_ratio")),
            "refresh_absorption_ratio": _safe_float(base.get("refresh_absorption_ratio")),
            "refresh_decision_basis_counts": dict(base.get("refresh_decision_basis_counts") or {}),
            "revision_trigger_reason_counts": dict(base.get("revision_trigger_reason_counts") or {}),
            "generator_mode_submission_metrics": dict(base.get("generator_mode_submission_metrics") or {}),
            "tested_object_hash_changed_count": int(base.get("tested_object_hash_changed_count") or 0),
            "existing_identity_available_count": int(base.get("existing_identity_available_count") or 0),
            "existing_tested_object_available_count": int(base.get("existing_tested_object_available_count") or 0),
            "target_alignment_violation_counts": dict(base.get("target_alignment_violation_counts") or {}),
            "generator_precompile_reject_reason_counts": dict(
                base.get("generator_precompile_reject_reason_counts") or {}
            ),
            "contract_reject_reason_counts": dict(base.get("contract_reject_reason_counts") or {}),
            "feedback_control_mode_counts": dict(base.get("feedback_control_mode_counts") or {}),
            "feedback_legacy_control_mode_counts": dict(
                base.get("feedback_legacy_control_mode_counts") or base.get("feedback_control_mode_counts") or {}
            ),
            "feedback_skill_control_mode_counts": dict(base.get("feedback_skill_control_mode_counts") or {}),
            "feedback_target_pool_control_mode_counts": dict(
                base.get("feedback_target_pool_control_mode_counts") or {}
            ),
            "feedback_holding_bucket_control_mode_counts": dict(
                base.get("feedback_holding_bucket_control_mode_counts") or {}
            ),
            "feedback_generator_mode_control_mode_counts": dict(
                base.get("feedback_generator_mode_control_mode_counts") or {}
            ),
            "feedback_skill_target_pool_control_mode_counts": dict(
                base.get("feedback_skill_target_pool_control_mode_counts") or {}
            ),
            "feedback_skill_holding_bucket_control_mode_counts": dict(
                base.get("feedback_skill_holding_bucket_control_mode_counts") or {}
            ),
            "feedback_skill_generator_mode_control_mode_counts": dict(
                base.get("feedback_skill_generator_mode_control_mode_counts") or {}
            ),
            "submission_lane_counts": submission_lane_counts,
            "submission_action_type_counts": submission_action_type_counts,
            "strategy_status_counts": strategy_status_counts,
            "source_mix": _source_mix(incubation_records),
            "family_mix": _family_mix(incubation_records),
            "gate_hit": {
                "gate_3_input": int(base.get("gate_3_input") or 0),
                "gate_3_passed": int(base.get("gate_3_passed") or 0),
                "gate_3_failed": int(base.get("gate_3_failed") or 0),
                "submitted_count": int(base.get("submitted") or 0),
                "created_strategy_pool_count": int(base.get("created_strategy_pool") or 0),
            },
            "refresh_ratio": _refresh_ratio(incubation_records),
            "promotion_ratio": _promotion_ratio(
                int(base.get("live_ready_review_count") or live_review_ready_count),
                len(incubation_records),
            ),
        },
        "live_ready_summary": {
            "live_candidate_ready_count": live_candidate_ready_count,
            "live_review_ready_count": live_review_ready_count,
            "live_ready_review_count": int(base.get("live_ready_review_count") or 0),
            "direct_trade_candidate_count": int(base.get("direct_trade_candidate_count") or 0),
            "paper_account_bound_count": int(base.get("paper_account_bound_count") or 0),
            "runtime_review_count": int(base.get("runtime_review_count") or 0),
            "promotion_review_count": int(base.get("promotion_review_count") or 0),
            "submission_action_type_counts": submission_action_type_counts,
            "promotion_review_status_counts": dict(base.get("promotion_review_status_counts") or {}),
            "source_mix": _source_mix(live_ready_records),
            "family_mix": _family_mix(live_ready_records),
            "gate_hit": {
                "live_candidate_ready_count": live_candidate_ready_count,
                "live_review_ready_count": live_review_ready_count,
                "live_ready_review_count": int(base.get("live_ready_review_count") or 0),
                "direct_trade_candidate_count": int(base.get("direct_trade_candidate_count") or 0),
                "paper_account_bound_count": int(base.get("paper_account_bound_count") or 0),
                "runtime_review_count": int(base.get("runtime_review_count") or 0),
                "promotion_review_count": int(base.get("promotion_review_count") or 0),
            },
            "refresh_ratio": _refresh_ratio(live_ready_records),
            "promotion_ratio": _promotion_ratio(
                int(base.get("promotion_review_count") or 0),
                max(
                    int(base.get("live_ready_review_count") or 0),
                    len(live_ready_records),
                ),
            ),
        },
    }
