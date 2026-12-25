"""Gate-3 的待处理、完成和历史格式报告。"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List, Optional

from ..compact_contracts import compact_backtest_report as _compact_backtest_report_for_gate


def _normalized_gate_3_counts(submission_result: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    payload = dict(submission_result or {})
    input_count = int(payload.get("gate_3_input", payload.get("submitted", 0)))
    submitted = int(payload.get("submitted", 0))
    passed_count = int(payload.get("gate_3_passed", payload.get("passed_quality_gate", 0)))
    failed_count = int(payload.get("gate_3_failed", max(input_count - passed_count, 0)))
    provisional_passed_count = int(payload.get("gate_3_provisional_passed", 0))
    return {
        "input_count": input_count,
        "submitted": submitted,
        "passed_count": passed_count,
        "failed_count": failed_count,
        "provisional_passed_count": provisional_passed_count,
    }


def build_pending_gate_3_report(pending_count: int) -> Dict[str, Any]:
    return {
        "status": "pending_submission_gate",
        "input_count": int(pending_count),
        "passed_count": 0,
        "failed_count": 0,
        "pending_count": int(pending_count),
        "delegate": "submission_gate.run_submission_quality_gate",
        "reason": "gate_3_executes_during_submission",
    }


def build_completed_gate_3_report(submission_result: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    payload = dict(submission_result or {})
    counts = _normalized_gate_3_counts(payload)
    evidence = {}
    if "gate3_audit_evidence_counts" in payload:
        evidence = {"gate3_audit_evidence_counts": dict(payload["gate3_audit_evidence_counts"] or {})}
    return {
        "gate_3": {
            "status": "completed_submission_gate",
            "input_count": counts["input_count"],
            "passed_count": counts["passed_count"],
            "failed_count": counts["failed_count"],
            "pending_count": 0,
            "provisional_passed_count": counts["provisional_passed_count"],
            "recorded_count": int(payload.get("gate_3_recorded") or 0),
            "quality_recorded_count": int(
                payload.get("gate3_quality_recorded")
                or payload.get("gate3_record_quality_qualified_count")
                or 0
            ),
            "diagnostic_recorded_count": int(payload.get("gate3_record_diagnostic_only_count") or 0),
            "failure_reason_topn": list(payload.get("gate_3_failure_reason_topn") or []),
            "gate3_audit_failed_count": int(payload.get("gate3_audit_failed_count") or counts["failed_count"]),
            **evidence,
            "observe_admitted_count": int(payload.get("observe_admitted_count") or 0),
            "pre_observe_hard_reject_count": int(payload.get("pre_observe_hard_reject_count") or 0),
            "formal_incubation_count": int(payload.get("formal_incubation_count") or 0),
            "observe_incubation_count": int(payload.get("observe_incubation_count") or 0),
            "diagnostic_observation_count": int(payload.get("diagnostic_observation_count") or 0),
            "live_ready_review_count": int(payload.get("live_ready_review_count") or 0),
            "deferred_submission_count": int(payload.get("deferred_submission_count") or 0),
            "research_only_count": int(payload.get("research_only_count") or 0),
            "strict_incubation_ready_count": int(payload.get("strict_incubation_ready_count") or 0),
        },
        "final_decision": {
            "stage": "gate_3",
            "passed_count": counts["passed_count"],
            "failed_count": counts["failed_count"],
            "provisional_passed_count": counts["provisional_passed_count"],
            "recorded_count": int(payload.get("gate_3_recorded") or 0),
            "quality_recorded_count": int(
                payload.get("gate3_quality_recorded")
                or payload.get("gate3_record_quality_qualified_count")
                or 0
            ),
            "diagnostic_recorded_count": int(payload.get("gate3_record_diagnostic_only_count") or 0),
            "gate3_audit_failed_count": int(payload.get("gate3_audit_failed_count") or counts["failed_count"]),
            **evidence,
            "observe_admitted_count": int(payload.get("observe_admitted_count") or 0),
            "pre_observe_hard_reject_count": int(payload.get("pre_observe_hard_reject_count") or 0),
            "formal_incubation_count": int(payload.get("formal_incubation_count") or 0),
            "observe_incubation_count": int(payload.get("observe_incubation_count") or 0),
            "diagnostic_observation_count": int(payload.get("diagnostic_observation_count") or 0),
            "live_ready_review_count": int(payload.get("live_ready_review_count") or 0),
            "deferred_submission_count": int(payload.get("deferred_submission_count") or 0),
            "research_only_count": int(payload.get("research_only_count") or 0),
        },
    }


def build_legacy_gate_report(
    candidates: List[dict],
    passed: List[dict],
    backtest_report: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """为尚未切到统一 GateRunner 的调用方构造兼容 gate_report。"""
    backtest_report = _compact_backtest_report_for_gate(backtest_report or {})
    backtest_summary = dict(backtest_report.get("summary") or {})
    gate_2_passed = int(backtest_summary.get("passed_count", len(passed)))
    gate_2_input = int(backtest_summary.get("input_count", len(candidates)))
    gate_2_failed = int(backtest_summary.get("failed_count", max(gate_2_input - gate_2_passed, 0)))
    return {
        "gate_0": {
            "status": "legacy_backtest_only",
            "passed_count": None,
            "failed_count": None,
            "reason": "gate_0_not_recorded_in_legacy_path",
        },
        "pre_gate": {
            "status": "legacy_backtest_only",
            "passed_count": None,
            "failed_count": None,
            "reason": "pre_gate_not_recorded_in_legacy_path",
        },
        "gate_1": {
            "status": "legacy_backtest_only",
            "passed_count": None,
            "failed_count": None,
            "reason": "gate_1_not_recorded_in_legacy_path",
        },
        "gate_2": {
            "status": "legacy_backtest_only",
            "input_count": gate_2_input,
            "passed_count": gate_2_passed,
            "failed_count": gate_2_failed,
            "report": backtest_report,
        },
        "gate_3": build_pending_gate_3_report(gate_2_passed),
        "final_decision": {
            "stage": "gate_2",
            "passed_count": gate_2_passed,
            "pending_submission_gate_count": gate_2_passed,
        },
    }


def finalize_gate_report(
    base_gate_report: Optional[Dict[str, Any]],
    submission_result: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """将 Gate-3 提交结果合并进 Gate-0/1/2 报告，形成最终门禁闭环。"""
    merged = deepcopy(base_gate_report or {})
    submission_result = dict(submission_result or {})
    submit_gate_report = dict(submission_result.get("gate_report") or {})
    completed_gate_report = build_completed_gate_3_report(submission_result)
    merged["gate_3"] = dict(submit_gate_report.get("gate_3") or completed_gate_report["gate_3"])
    merged["final_decision"] = dict(
        submit_gate_report.get("final_decision") or completed_gate_report["final_decision"]
    )
    return merged
