"""分阶段准入契约和旧版门禁映射。"""
from __future__ import annotations

from typing import Any

from .fields import (
    GATE_ARTIFACT_V2_CONTRACT_VERSION,
    _candidate_artifact_ids,
    _candidate_payload_value,
    _candidate_prediction_trace_id,
    _candidate_retrieval_context_ids,
    _candidate_spec_completeness,
    _candidate_trace_ids,
    _compact_list,
    _normalize_hard_failure_entry,
    _normalized_text,
    _safe_int,
    _string,
    _unique_hard_failures,
)
from .prediction import (
    _build_prediction_trace_ledger,
    _build_prediction_trace_summary,
    _build_protocol_version_summary,
)
from .validation import _count_by, _family_outcome_summary, _top_counts


def _legacy_gate_mapping(
    *,
    quality_gate_report: dict[str, Any] | None = None,
    submit_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    quality = dict(quality_gate_report or {})
    submit = dict(submit_result or {})
    legacy_gate_executed = quality.get("legacy_gate_executed")
    if legacy_gate_executed is None:
        legacy_gate_executed = bool(
            quality.get("gate_0")
            or quality.get("pre_gate")
            or quality.get("gate_1")
            or quality.get("gate_2")
        )
    legacy_funnel_executed = quality.get("legacy_funnel_executed")
    if legacy_funnel_executed is None:
        legacy_funnel_executed = bool(legacy_gate_executed)
    return {
        "artifact_mode": _string(quality.get("evidence_scoring_mode")) or "legacy_gate_mapping",
        "legacy_gate_executed": bool(legacy_gate_executed),
        "legacy_funnel_executed": bool(legacy_funnel_executed),
        "legacy_gate_report_mode": _string(quality.get("legacy_gate_report_mode")) or None,
        "evidence_scoring_mode": _string(quality.get("evidence_scoring_mode")) or None,
        "gate_a": ["gate_0", "pre_gate", "gate_1", "semantic_contract", "strategy_reviewer"],
        "gate_b": ["gate_2", "gate_3", "submission_gate", "dedup", "submit"],
        "gate_c": [
            "signal_quality",
            "execution_quality",
            "execution_audit_gate_status",
            "hard_gate_result",
            "promotion_ready",
        ],
        "legacy_counts": {
            "gate_0_passed": _safe_int(dict(quality.get("gate_0") or {}).get("passed_count")),
            "pre_gate_passed": _safe_int(dict(quality.get("pre_gate") or {}).get("passed_count")),
            "gate_1_passed": _safe_int(dict(quality.get("gate_1") or {}).get("passed_count")),
            "gate_2_passed": _safe_int(dict(quality.get("gate_2") or {}).get("passed_count")),
            "gate_3_passed": _safe_int(dict(quality.get("gate_3") or {}).get("passed_count")),
            "submitted": _safe_int(submit.get("submitted")),
        },
    }


def build_gate_a_artifact(
    *,
    candidates: list[dict[str, Any]] | None = None,
    quality_gate_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    quality = dict(quality_gate_report or {})
    gate_0 = dict(quality.get("gate_0") or {})
    pre_gate = dict(quality.get("pre_gate") or {})
    gate_1 = dict(quality.get("gate_1") or {})
    items = [dict(item or {}) for item in list(candidates or []) if isinstance(item, dict)]
    completeness_counts = _count_by(
        items,
        lambda item: _candidate_spec_completeness(item) or "unknown",
    )
    blocking_reason_counts: dict[str, int] = {}
    evidence_gap_codes: list[str] = []
    revision_actions: list[str] = []
    evidence_refs: list[str] = []
    hard_failures: list[dict[str, Any]] = []
    artifact_ids: list[str] = []
    retrieval_context_ids: list[str] = []
    for item in items:
        for issue in list(_candidate_payload_value(item, "completion_issues") or []):
            payload = dict(issue or {})
            reason_code = _string(payload.get("reason_code") or payload.get("issue") or payload.get("field"))
            if reason_code:
                blocking_reason_counts[reason_code] = blocking_reason_counts.get(reason_code, 0) + 1
                decision = _normalized_text(payload.get("decision") or payload.get("severity"))
                if decision == "reject":
                    failure = _normalize_hard_failure_entry(
                        reason_code,
                        issue=_string(payload.get("issue")) or "hard_failure",
                        field=payload.get("field"),
                    )
                    if failure:
                        hard_failures.append(failure)
                else:
                    evidence_gap_codes.append(reason_code)
            field_name = _string(payload.get("field"))
            if field_name:
                action = f"provide_required_research_field:{field_name}"
                if action not in revision_actions:
                    revision_actions.append(action)
        for failure in list(_candidate_payload_value(item, "hard_failures") or []):
            payload = dict(failure or {})
            normalized = _normalize_hard_failure_entry(
                payload.get("reason_code") or payload.get("issue"),
                issue=_string(payload.get("issue")) or "hard_failure",
                field=payload.get("field"),
                detail=payload.get("detail"),
            )
            if normalized:
                hard_failures.append(normalized)
        if bool(_candidate_payload_value(item, "execution_semantic_gap")):
            blocking_reason_counts["execution_semantic_gap"] = blocking_reason_counts.get("execution_semantic_gap", 0) + 1
            failure = _normalize_hard_failure_entry(
                "execution_semantic_gap",
                issue="execution_semantic_gap",
            )
            if failure:
                hard_failures.append(failure)
            if "repair_execution_semantic_gap" not in revision_actions:
                revision_actions.append("repair_execution_semantic_gap")
        for field_name in list(_candidate_payload_value(item, "semantic_contract_missing_fields") or []):
            key = _string(field_name)
            if key:
                reason_code = f"semantic_contract_missing:{key}"
                blocking_reason_counts[reason_code] = blocking_reason_counts.get(reason_code, 0) + 1
                failure = _normalize_hard_failure_entry(
                    reason_code,
                    issue="semantic_contract_missing_field",
                    field=key,
                )
                if failure:
                    hard_failures.append(failure)
                action = f"repair_semantic_contract_field:{key}"
                if action not in revision_actions:
                    revision_actions.append(action)
        trace_id = _candidate_prediction_trace_id(item)
        if trace_id and trace_id not in evidence_refs:
            evidence_refs.append(trace_id)
        for artifact_id in _candidate_artifact_ids(item):
            if artifact_id not in artifact_ids:
                artifact_ids.append(artifact_id)
        for context_id in _candidate_retrieval_context_ids(item):
            if context_id not in retrieval_context_ids:
                retrieval_context_ids.append(context_id)
    has_activity = bool(items or quality)
    blocked = bool(
        _safe_int(gate_0.get("failed_count"))
        or _safe_int(pre_gate.get("failed_count"))
        or _safe_int(gate_1.get("failed_count"))
        or blocking_reason_counts
    )
    hard_failures = _unique_hard_failures(hard_failures)
    decision = "reject" if hard_failures else "revise" if blocked else "pass"
    return {
        "contract_version": GATE_ARTIFACT_V2_CONTRACT_VERSION,
        "gate_name": "gate_a",
        "stage": "gate_a",
        "decision": decision,
        "status": "pending" if not has_activity else "blocked" if blocked else "passed",
        "hard_failures": hard_failures,
        "evidence_gap_codes": _compact_list(evidence_gap_codes, limit=16),
        "artifact_ids": artifact_ids[:16],
        "retrieval_context_ids": retrieval_context_ids[:16],
        "trace_ids": evidence_refs[:12],
        "family_outcome_summary": _family_outcome_summary(items),
        "blocking_reasons": _top_counts(blocking_reason_counts, label_key="reason_code"),
        "warnings": ["spec_completeness_incomplete"] if completeness_counts.get("incomplete") else [],
        "revision_actions": revision_actions[:12],
        "evidence_refs": evidence_refs[:12],
        "legacy_gate_mapping": ["gate_0", "pre_gate", "gate_1"],
        "input_count": len(items),
        "gate_0_passed": _safe_int(gate_0.get("passed_count")),
        "pre_gate_passed": _safe_int(pre_gate.get("passed_count")),
        "gate_1_passed": _safe_int(gate_1.get("passed_count")),
        "spec_completeness_counts": completeness_counts,
    }


def build_gate_b_artifact(
    *,
    quality_gate_report: dict[str, Any] | None = None,
    backtest_report: dict[str, Any] | None = None,
    submit_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    quality = dict(quality_gate_report or {})
    backtest = dict(backtest_report or {})
    submit = dict(submit_result or {})
    gate_2 = dict(quality.get("gate_2") or {})
    gate_3 = dict(quality.get("gate_3") or {})
    backtest_summary = dict(backtest.get("summary") or {})
    strategies = [dict(item or {}) for item in list(submit.get("strategies") or []) if isinstance(item, dict)]
    failure_reason_counts = {
        _string(item.get("reason") or item.get("reason_code")): _safe_int(item.get("count"))
        for item in list(gate_3.get("failure_reason_topn") or submit.get("gate_3_failure_reason_topn") or [])
        if _string(item.get("reason") or item.get("reason_code"))
    }
    blocked = bool(_safe_int(gate_3.get("failed_count") or submit.get("gate_3_failed")))
    has_activity = bool(quality or backtest or submit)
    hard_failures = _unique_hard_failures(
        [
            _normalize_hard_failure_entry(code, issue="submission_gate_blocker")
            for code in failure_reason_counts
        ]
    )
    warnings = _compact_list(gate_3.get("warning_codes") or submit.get("warning_codes") or [])
    trace_ids: list[str] = []
    artifact_ids: list[str] = []
    retrieval_context_ids: list[str] = []
    review_decision_counts: dict[str, int] = {}
    sample_business_admission_decision: dict[str, Any] = {}
    sample_benchmark_comparison: dict[str, Any] = {}
    sample_cost_sensitivity_summary: dict[str, Any] = {}
    sample_cash_sleeve_audit: dict[str, Any] = {}
    for item in strategies:
        review_decision = _normalized_text(
            dict(item.get("gate_b") or {}).get("review_decision")
            or dict(item.get("business_admission_decision") or {}).get("decision")
            or item.get("gate_b_review_decision")
        )
        if review_decision:
            review_decision_counts[review_decision] = review_decision_counts.get(review_decision, 0) + 1
        if not sample_business_admission_decision:
            sample_business_admission_decision = dict(
                dict(item.get("gate_b") or {}).get("business_admission_decision")
                or item.get("business_admission_decision")
                or {}
            )
        if not sample_benchmark_comparison:
            sample_benchmark_comparison = dict(
                dict(item.get("gate_b") or {}).get("benchmark_comparison")
                or item.get("benchmark_comparison")
                or {}
            )
        if not sample_cost_sensitivity_summary:
            sample_cost_sensitivity_summary = dict(
                dict(item.get("gate_b") or {}).get("cost_sensitivity_summary")
                or item.get("cost_sensitivity_summary")
                or {}
            )
        if not sample_cash_sleeve_audit:
            sample_cash_sleeve_audit = dict(
                dict(item.get("gate_b") or {}).get("cash_sleeve_audit")
                or item.get("cash_sleeve_audit")
                or {}
            )
        for trace_id in _candidate_trace_ids(item):
            if trace_id not in trace_ids:
                trace_ids.append(trace_id)
        for artifact_id in _candidate_artifact_ids(item):
            if artifact_id not in artifact_ids:
                artifact_ids.append(artifact_id)
        for context_id in _candidate_retrieval_context_ids(item):
            if context_id not in retrieval_context_ids:
                retrieval_context_ids.append(context_id)
    decision = "block" if blocked else "pass" if has_activity else "pending"
    review_decision = "pending"
    if review_decision_counts.get("reject"):
        review_decision = "reject"
    elif review_decision_counts.get("revise"):
        review_decision = "revise"
    elif has_activity:
        review_decision = "pass"
    return {
        "contract_version": GATE_ARTIFACT_V2_CONTRACT_VERSION,
        "gate_name": "gate_b",
        "stage": "gate_b",
        "decision": decision,
        "review_decision": review_decision,
        "status": (
            "pending"
            if not has_activity
            else "blocked"
            if blocked
            else "passed"
            if _safe_int(submit.get("submitted") or gate_3.get("passed_count") or gate_2.get("passed_count"))
            else "pending"
        ),
        "hard_failures": hard_failures,
        "evidence_gap_codes": warnings,
        "artifact_ids": artifact_ids[:16],
        "retrieval_context_ids": retrieval_context_ids[:16],
        "trace_ids": trace_ids[:12],
        "family_outcome_summary": _family_outcome_summary(strategies),
        "blocking_reasons": _top_counts(failure_reason_counts, label_key="reason_code"),
        "warnings": warnings,
        "evidence_refs": [],
        "legacy_gate_mapping": ["gate_2", "gate_3"],
        "business_admission_decision_distribution": review_decision_counts,
        "business_admission_decision": sample_business_admission_decision,
        "benchmark_comparison": sample_benchmark_comparison,
        "cost_sensitivity_summary": sample_cost_sensitivity_summary,
        "cash_sleeve_audit": sample_cash_sleeve_audit,
        "gate_2_input": _safe_int(gate_2.get("input_count"), _safe_int(backtest_summary.get("input_count"))),
        "gate_2_passed": _safe_int(gate_2.get("passed_count"), _safe_int(backtest_summary.get("passed_count"))),
        "gate_2_failed": _safe_int(gate_2.get("failed_count"), _safe_int(backtest_summary.get("failed_count"))),
        "gate_3_input": _safe_int(gate_3.get("input_count"), _safe_int(submit.get("gate_3_input"))),
        "gate_3_passed": _safe_int(gate_3.get("passed_count"), _safe_int(submit.get("gate_3_passed"))),
        "gate_3_failed": _safe_int(gate_3.get("failed_count"), _safe_int(submit.get("gate_3_failed"))),
        "gate_3_provisional_passed": _safe_int(
            gate_3.get("provisional_passed_count"),
            _safe_int(submit.get("gate_3_provisional_passed")),
        ),
    }

def build_gate_c_artifact(
    *,
    submit_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = dict(submit_result or {})
    strategies = [dict(item or {}) for item in list(payload.get("strategies") or []) if isinstance(item, dict)]
    signal_quality_counts = _count_by(
        strategies,
        lambda item: dict(item.get("signal_quality_snapshot") or {}).get("status") or item.get("signal_quality"),
    )
    execution_quality_counts = _count_by(
        strategies,
        lambda item: dict(item.get("execution_quality_snapshot") or {}).get("status") or item.get("execution_quality"),
    )
    execution_audit_counts = _count_by(strategies, lambda item: item.get("execution_audit_gate_status"))
    hard_gate_counts = _count_by(strategies, lambda item: item.get("hard_gate_result"))
    promotion_ready_count = sum(1 for item in strategies if bool(item.get("promotion_ready")))
    gate_blocker_counts: dict[str, int] = {}
    evidence_refs: list[str] = []
    evidence_gap_codes: list[str] = []
    hard_failures: list[dict[str, Any]] = []
    artifact_ids: list[str] = []
    retrieval_context_ids: list[str] = []
    for item in strategies:
        trace_id = _string(item.get("prediction_trace_id") or item.get("trace_id"))
        if trace_id and trace_id not in evidence_refs:
            evidence_refs.append(trace_id)
        for reason in list(item.get("gate_blockers") or item.get("reasons") or []):
            code = _string(reason)
            if code:
                gate_blocker_counts[code] = gate_blocker_counts.get(code, 0) + 1
                failure = _normalize_hard_failure_entry(code, issue="promotion_gate_blocker")
                if failure:
                    hard_failures.append(failure)
        execution_audit_gate_status = _normalized_text(item.get("execution_audit_gate_status"))
        if execution_audit_gate_status in {
            "missing",
            "bootstrap_pending",
            "insufficient_samples",
            "bootstrap_ready",
            "insufficient_evidence",
        }:
            evidence_gap_codes.append(f"execution_audit_gate:{execution_audit_gate_status}")
        for code in list(item.get("evidence_gap_codes") or []):
            token = _string(code)
            if token:
                evidence_gap_codes.append(token)
        for artifact_id in _candidate_artifact_ids(item):
            if artifact_id not in artifact_ids:
                artifact_ids.append(artifact_id)
        for context_id in _candidate_retrieval_context_ids(item):
            if context_id not in retrieval_context_ids:
                retrieval_context_ids.append(context_id)
    blocked = bool(gate_blocker_counts)
    hard_failures = _unique_hard_failures(hard_failures)
    return {
        "contract_version": GATE_ARTIFACT_V2_CONTRACT_VERSION,
        "gate_name": "gate_c",
        "stage": "gate_c",
        "decision": "block" if blocked else "observe" if strategies else "pending",
        "status": "blocked" if blocked else "observe" if strategies else "pending",
        "hard_failures": hard_failures,
        "evidence_gap_codes": _compact_list(evidence_gap_codes, limit=16),
        "artifact_ids": artifact_ids[:16],
        "retrieval_context_ids": retrieval_context_ids[:16],
        "trace_ids": evidence_refs[:12],
        "family_outcome_summary": _family_outcome_summary(strategies),
        "blocking_reasons": _top_counts(gate_blocker_counts, label_key="reason_code"),
        "warnings": [],
        "evidence_refs": evidence_refs[:12],
        "legacy_gate_mapping": [
            "signal_quality",
            "execution_quality",
            "execution_audit_gate_status",
            "hard_gate_result",
            "promotion_ready",
        ],
        "signal_quality_distribution": signal_quality_counts,
        "execution_quality_distribution": execution_quality_counts,
        "execution_audit_gate_status_distribution": execution_audit_counts,
        "hard_gate_result_distribution": hard_gate_counts,
        "promotion_ready_count": promotion_ready_count,
        "promotion_ready_rate": round(promotion_ready_count / max(len(strategies), 1), 4) if strategies else 0.0,
    }


def build_gate_artifact_v2(
    *,
    candidates: list[dict[str, Any]] | None = None,
    quality_gate_report: dict[str, Any] | None = None,
    backtest_report: dict[str, Any] | None = None,
    submit_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gate_a = build_gate_a_artifact(
        candidates=candidates,
        quality_gate_report=quality_gate_report,
    )
    gate_b = build_gate_b_artifact(
        quality_gate_report=quality_gate_report,
        backtest_report=backtest_report,
        submit_result=submit_result,
    )
    gate_c = build_gate_c_artifact(
        submit_result=submit_result,
    )
    return {
        "contract_version": GATE_ARTIFACT_V2_CONTRACT_VERSION,
        "available": any(
            gate.get("status") not in {"pending", ""}
            for gate in (gate_a, gate_b, gate_c)
        ),
        "gate_a": gate_a,
        "gate_b": gate_b,
        "gate_c": gate_c,
        "legacy_gate_mapping": _legacy_gate_mapping(
            quality_gate_report=quality_gate_report,
            submit_result=submit_result,
        ),
        "protocol_versions": _build_protocol_version_summary(
            candidates=candidates,
            submit_result=submit_result,
        ),
        "prediction_trace_summary": _build_prediction_trace_summary(
            candidates=candidates,
            submit_result=submit_result,
        ),
        "prediction_trace_ledger": _build_prediction_trace_ledger(
            candidates=candidates,
            submit_result=submit_result,
        ),
    }
