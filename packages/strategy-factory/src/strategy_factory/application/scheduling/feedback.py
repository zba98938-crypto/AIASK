"""Update the persistent family admission history using the current cycle only."""

from __future__ import annotations

from ...contracts.evidence import identity_view


from collections import Counter
from typing import Any


_GATE3_WEAK_STAT_REASON_MARKERS = (
    "weak_wf_ic_ir",
    "weak_pkf_ic",
    "weak_bootstrap_ci_lower",
    "weak_param_sensitivity",
    "missing_statistical_metrics",
    "missing_wf_ic_ir",
    "missing_pkf_ic",
    "missing_bootstrap_ci_lower",
    "win_rate_",
    "purged_kfold_ic_",
    "walk_forward_ic_ir_",
    "bootstrap_ci_lower_",
)


def _scheduler_feedback_safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except Exception:
        return int(default)


def _scheduler_feedback_safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return float(default)
        return float(value)
    except Exception:
        return float(default)


def _scheduler_feedback_family(value: Any) -> str:
    return str(value or "").strip().lower()


def _scheduler_feedback_is_weak_stat_reason(reason: Any) -> bool:
    token = str(reason or "").strip().lower()
    if not token:
        return False
    return any(marker in token for marker in _GATE3_WEAK_STAT_REASON_MARKERS)


def _scheduler_feedback_reason_topn(*reason_sources: Any, limit: int = 5) -> list[dict[str, Any]]:
    counter: Counter[str] = Counter()
    for source in reason_sources:
        if isinstance(source, dict):
            reason = str(source.get("reason_code") or source.get("reason") or source.get("code") or "").strip()
            count = _scheduler_feedback_safe_int(source.get("count"), 1)
            if reason:
                counter[reason] += max(1, count)
            continue
        if isinstance(source, (list, tuple, set)):
            for item in source:
                if isinstance(item, dict):
                    reason = str(item.get("reason_code") or item.get("reason") or item.get("code") or "").strip()
                    count = _scheduler_feedback_safe_int(item.get("count"), 1)
                else:
                    reason = str(item or "").strip()
                    count = 1
                if reason:
                    counter[reason] += max(1, count)
            continue
        reason = str(source or "").strip()
        if reason:
            counter[reason] += 1
    return [
        {"reason_code": reason, "count": int(count)} for reason, count in counter.most_common(max(1, int(limit or 5)))
    ]


def _scheduler_feedback_submission_payload(results: dict[str, Any]) -> dict[str, Any]:
    stages = dict((results or {}).get("stages") or {})
    return dict((results or {}).get("submit_result") or stages.get("submit") or {})


def _scheduler_feedback_submission_family(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    family_summary = dict(payload.get("family_outcome_summary") or {})
    provenance = dict(payload.get("candidate_provenance") or {})
    params = dict(payload.get("params") or {})
    nested_provenance = dict(params.get("candidate_provenance") or {})
    return _scheduler_feedback_family(
        family_summary.get("candidate_family")
        or payload.get("candidate_family")
        or provenance.get("candidate_family")
        or nested_provenance.get("candidate_family")
        or payload.get("strategy_type")
        or family_summary.get("strategy_type")
    )


def _scheduler_feedback_submission_reasons(item: dict[str, Any]) -> list[str]:
    payload = dict(item or {})
    gate = dict(payload.get("gate_3") or {})
    reasons: list[str] = []
    for source in (
        payload.get("reason_codes"),
        payload.get("reasons"),
        payload.get("admission_block_reasons"),
        gate.get("reason_codes"),
        gate.get("reasons"),
        gate.get("admission_block_reasons"),
    ):
        if isinstance(source, (list, tuple, set)):
            for reason in source:
                token = str(reason or "").strip()
                if token:
                    reasons.append(token)
        else:
            token = str(source or "").strip()
            if token:
                reasons.append(token)
    return reasons


def _scheduler_feedback_family_observations(
    results: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    payload = dict(results or {})
    submit = _scheduler_feedback_submission_payload(payload)
    summary = dict(payload.get("summary") or {})
    family_counts = dict(
        (submit.get("incubation_budget_summary") or {}).get("family_counts")
        or summary.get("incubation_budget_family_counts")
        or {}
    )
    topn = _scheduler_feedback_reason_topn(
        submit.get("gate_3_failure_reason_topn"),
        submit.get("gate_3_failure_topn"),
        summary.get("gate_3_failure_reason_topn"),
        summary.get("gate_3_failure_topn"),
    )
    total_input = _scheduler_feedback_safe_int(
        submit.get("gate_3_input"),
        _scheduler_feedback_safe_int(summary.get("gate_3_input")),
    )
    total_passed = _scheduler_feedback_safe_int(
        submit.get("gate_3_passed"),
        _scheduler_feedback_safe_int(summary.get("gate_3_passed")),
    )
    total_submitted = _scheduler_feedback_safe_int(
        submit.get("submitted"),
        _scheduler_feedback_safe_int(summary.get("submitted")),
    )
    total_failed = _scheduler_feedback_safe_int(
        submit.get("gate_3_failed"),
        max(total_input - total_passed, 0),
    )
    total_audit_only = _scheduler_feedback_safe_int(
        submit.get("created_audit_only"),
        _scheduler_feedback_safe_int(summary.get("created_audit_only")),
    )
    total_recorded = _scheduler_feedback_safe_int(
        submit.get("gate_3_recorded"),
        _scheduler_feedback_safe_int(summary.get("gate_3_recorded")),
    )
    observations: dict[str, dict[str, Any]] = {}

    for raw_item in list(submit.get("strategies") or []):
        if not isinstance(raw_item, dict):
            continue
        item = dict(raw_item or {})
        family = _scheduler_feedback_submission_family(item)
        if not family:
            continue
        gate = dict(item.get("gate_3") or {})
        status = str(item.get("status") or "").strip().lower()
        passed = bool(item.get("passed") or gate.get("passed"))
        submitted = bool(item.get("submitted") or status in {"submitted", "incubating", "listed"})
        audit_only = bool(
            item.get("created_audit_only") or item.get("diagnostic_only") or status in {"diagnostic", "rejected"}
        )
        recorded = bool(item.get("gate_3_recorded") or item.get("gate3_record_only") or item.get("record_only"))
        reasons = _scheduler_feedback_submission_reasons(item)
        bucket = observations.setdefault(
            family,
            {
                "gate_3_input_count": 0,
                "gate_3_passed_count": 0,
                "submitted_count": 0,
                "gate_3_recorded_count": 0,
                "gate_3_failed_count": 0,
                "created_audit_only_count": 0,
                "weak_stat_failure_count": 0,
                "reasons": [],
            },
        )
        bucket["gate_3_input_count"] += 1
        if passed:
            bucket["gate_3_passed_count"] += 1
        else:
            bucket["gate_3_failed_count"] += 1
        if submitted:
            bucket["submitted_count"] += 1
        if recorded:
            bucket["gate_3_recorded_count"] += 1
        if audit_only:
            bucket["created_audit_only_count"] += 1
        if not passed and any(_scheduler_feedback_is_weak_stat_reason(reason) for reason in reasons):
            bucket["weak_stat_failure_count"] += 1
        bucket["reasons"].extend(reasons)

    # Exactly one family and complete totals allow exact attribution without estimating shares.
    if not observations and len(family_counts) == 1 and total_input > 0:
        name, size = next(iter(family_counts.items()))
        family = _scheduler_feedback_family(name)
        if family and _scheduler_feedback_safe_int(size) == total_input and total_failed == total_input:
            observations[family] = dict(gate_3_input_count=total_input, gate_3_failed_count=total_failed,
                gate_3_passed_count=total_passed, submitted_count=total_submitted,
                gate_3_recorded_count=total_recorded, created_audit_only_count=total_audit_only,
                weak_stat_failure_count=max((int(r.get('count') or 0) for r in topn
                    if _scheduler_feedback_is_weak_stat_reason(r.get('reason_code'))), default=0),
                reasons=[r.get('reason_code') for r in topn], single_family_aggregate=True)
    observed_count = sum(bucket["gate_3_input_count"] for bucket in observations.values())
    observed_failures = sum(bucket["gate_3_failed_count"] for bucket in observations.values())
    incomplete = (observed_count != total_input or observed_failures != total_failed
                  or total_passed + total_failed != total_input)

    aggregate = {
        "gate_3_input": total_input,
        "incomplete": incomplete,
        "observed_count": observed_count,
        "missing_count": max(0, total_input - observed_count),
        "gate_3_passed": total_passed,
        "gate_3_failed": total_failed,
        "submitted": total_submitted,
        "gate_3_recorded": total_recorded,
        "created_audit_only": total_audit_only,
        "gate_3_failure_reason_topn": topn,
        "weak_stat_failure_count": sum(
            int(item.get("count") or 0)
            for item in topn
            if _scheduler_feedback_is_weak_stat_reason(item.get("reason_code"))
        ),
    }
    return observations, aggregate


def update_scheduler_family_gate_feedback(
    existing_feedback: dict[str, dict[str, Any]] | None,
    results: dict[str, Any],
    *,
    cycle_count: int,
    alpha: float = 0.3,
    ema_floor: float = 0.15,
    exploration_reset_interval: int = 20,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    observations, aggregate = _scheduler_feedback_family_observations(results)
    feedback: dict[str, dict[str, Any]] = {
        _scheduler_feedback_family(family): dict(bucket or {})
        for family, bucket in dict(existing_feedback or {}).items()
        if _scheduler_feedback_family(family)
    }
    by_candidate = {}
    for certificate in results.get("tradeability_certificates") or []:
        if isinstance(certificate, dict) and certificate.get("candidate_id"):
            by_candidate.setdefault(certificate["candidate_id"], []).append(certificate)

    update_summary = {
        **aggregate,
        "source_identities": [
            identity_view(results, item, item.get("research_task"), *by_candidate.get(item.get("candidate_id"), ()))
            for item in _scheduler_feedback_submission_payload(results).get("strategies") or []
            if isinstance(item, dict)
        ],
    }
    if aggregate["incomplete"]:
        return feedback, {**update_summary, "updated": False, "reason": "incomplete_gate_cohort"}
    active_families = set(observations.keys())
    alpha = min(max(float(alpha), 0.01), 1.0)
    ema_floor = max(0.0, float(ema_floor))

    for family, obs in observations.items():
        previous = dict(feedback.get(family) or {})
        input_count = max(0, _scheduler_feedback_safe_int(obs.get("gate_3_input_count")))
        passed_count = max(0, _scheduler_feedback_safe_int(obs.get("gate_3_passed_count")))
        submitted_count = max(0, _scheduler_feedback_safe_int(obs.get("submitted_count")))
        recorded_count = max(0, _scheduler_feedback_safe_int(obs.get("gate_3_recorded_count")))
        failed_count = max(0, _scheduler_feedback_safe_int(obs.get("gate_3_failed_count")))
        audit_only_count = max(0, _scheduler_feedback_safe_int(obs.get("created_audit_only_count")))
        weak_count = max(0, _scheduler_feedback_safe_int(obs.get("weak_stat_failure_count")))
        pass_signal = float(max(passed_count, submitted_count))
        prev_submit_ema = _scheduler_feedback_safe_float(previous.get("ema_submit_count"))
        submit_ema = round(alpha * pass_signal + (1.0 - alpha) * prev_submit_ema, 4)
        prev_input_ema = _scheduler_feedback_safe_float(previous.get("gate_3_input_count_ema"))
        input_ema = round(alpha * float(input_count) + (1.0 - alpha) * prev_input_ema, 4)
        prev_pass_ema = _scheduler_feedback_safe_float(previous.get("gate_3_passed_count_ema"))
        pass_ema = round(alpha * float(passed_count) + (1.0 - alpha) * prev_pass_ema, 4)
        prev_fail_ema = _scheduler_feedback_safe_float(previous.get("gate_3_failed_count_ema"))
        fail_ema = round(alpha * float(failed_count) + (1.0 - alpha) * prev_fail_ema, 4)
        failure_rate = round(float(failed_count) / float(input_count), 4) if input_count > 0 else 0.0
        pass_rate = round(float(passed_count) / float(input_count), 4) if input_count > 0 else 1.0
        weak_rate = round(float(weak_count) / float(input_count), 4) if input_count > 0 else 0.0
        previous_streak = _scheduler_feedback_safe_int(previous.get("gate_3_failure_streak"))
        failure_streak = previous_streak + 1 if input_count > 0 and passed_count <= 0 and failed_count > 0 else 0
        cooldown_active = bool(previous.get("cooldown_active")) and failure_rate >= 0.55
        suppressed = bool(previous.get("suppressed")) and failure_rate >= 0.70
        freeze_active = bool(previous.get("freeze_active")) and failure_rate >= 0.85
        if input_count >= 2 and failure_rate >= 0.75:
            cooldown_active = True
        if (input_count >= 3 and failure_rate >= 0.95) or (failure_streak >= 2 and failure_rate >= 0.90):
            suppressed = True
        if failure_streak >= 3 and input_ema >= 8.0 and failure_rate >= 0.98:
            freeze_active = True
        if passed_count > 0:
            cooldown_active = failure_rate >= 0.75
            suppressed = failure_rate >= 0.95 and input_count >= 4
            freeze_active = False
        reasons = _scheduler_feedback_reason_topn(obs.get("reasons"), aggregate.get("gate_3_failure_reason_topn"))
        entry = {
            **previous,
            "ema_submit_count": submit_ema,
            "strategy_count": max(input_count, int(round(input_ema))),
            "gate_3_input_count": input_count,
            "gate_3_passed_count": passed_count,
            "submitted_count": submitted_count,
            "gate_3_recorded_count": recorded_count,
            "gate_3_failed_count": failed_count,
            "created_audit_only_count": audit_only_count,
            "weak_stat_failure_count": weak_count,
            "gate_3_input_count_ema": input_ema,
            "gate_3_passed_count_ema": pass_ema,
            "gate_3_failed_count_ema": fail_ema,
            "gate_failure_rate": failure_rate,
            "submission_gate_failure_rate": failure_rate,
            "weak_stat_failure_rate": weak_rate,
            "paper_hit_ratio": pass_rate,
            "promotion_ready_ratio": pass_rate,
            "raw_validation_c_rate": min(1.0, failure_rate),
            "raw_validation_d_rate": min(1.0, weak_rate if weak_count > 0 else failure_rate),
            "strict_incubation_ready_rate": pass_rate,
            "last_failure_reason_topn": reasons,
            "gate_3_failure_streak": failure_streak,
            "cooldown_active": cooldown_active,
            "suppressed": suppressed,
            "suppress_active": suppressed,
            "freeze_active": freeze_active,
        }
        feedback[family] = entry

    for family in list(feedback.keys()):
        if family in active_families:
            continue
        previous = dict(feedback.get(family) or {})
        prev_submit_ema = _scheduler_feedback_safe_float(previous.get("ema_submit_count"))
        previous["ema_submit_count"] = max(ema_floor, round((1.0 - alpha) * prev_submit_ema, 4))
        previous["gate_3_input_count_ema"] = round(
            (1.0 - alpha) * _scheduler_feedback_safe_float(previous.get("gate_3_input_count_ema")),
            4,
        )
        previous["gate_3_passed_count_ema"] = round(
            (1.0 - alpha) * _scheduler_feedback_safe_float(previous.get("gate_3_passed_count_ema")),
            4,
        )
        previous["gate_3_failed_count_ema"] = round(
            (1.0 - alpha) * _scheduler_feedback_safe_float(previous.get("gate_3_failed_count_ema")),
            4,
        )
        decayed_failure_rate = round(
            (1.0 - alpha) * _scheduler_feedback_safe_float(previous.get("gate_failure_rate")),
            4,
        )
        previous["gate_failure_rate"] = decayed_failure_rate
        previous["submission_gate_failure_rate"] = decayed_failure_rate
        if decayed_failure_rate < 0.55:
            previous["cooldown_active"] = False
            previous["suppressed"] = False
            previous["suppress_active"] = False
            previous["freeze_active"] = False
        feedback[family] = previous

    if exploration_reset_interval > 0 and cycle_count > 0 and cycle_count % exploration_reset_interval == 0:
        for data in feedback.values():
            if _scheduler_feedback_safe_float(data.get("ema_submit_count")) < ema_floor + 0.05:
                data["ema_submit_count"] = 0.5

    update_summary.update({
        "updated_family_count": len(active_families),
        "tracked_family_count": len(feedback),
        "active_families": sorted(active_families),
        "control_counts": dict(
            Counter(
                "freeze"
                if bucket.get("freeze_active")
                else "suppress"
                if bucket.get("suppressed")
                else "cooldown"
                if bucket.get("cooldown_active")
                else "normal"
                for bucket in feedback.values()
            )
        ),
    })
    return feedback, update_summary
