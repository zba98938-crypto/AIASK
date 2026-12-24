"""Compare completed runs for service objectives and the architecture review."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from ...contracts.candidate_contract import build_candidate_contract_hash
from ..services.cycle_audit import _normalize_text, _safe_float, _safe_int, _safe_ratio
from .policy import MARKET_TIMEZONE as _MARKET_TIMEZONE


def _governance_status(*, critical: bool = False, warning: bool = False, available: bool = True) -> str:
    if not available:
        return "unavailable"
    if critical:
        return "critical"
    if warning:
        return "warning"
    return "healthy"


def _iso_week_label(value: Any = None) -> str:
    resolved = None
    if isinstance(value, datetime):
        resolved = value
    elif value is not None:
        try:
            resolved = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except Exception:
            resolved = None
    if resolved is None:
        resolved = datetime.now(_MARKET_TIMEZONE)
    if resolved.tzinfo is None:
        resolved = resolved.replace(tzinfo=_MARKET_TIMEZONE)
    iso = resolved.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _iter_strategy_records(results: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    submit_stage = dict(((results or {}).get("stages") or {}).get("submit") or {})
    records = submit_stage.get("strategies")
    if isinstance(records, list):
        return [dict(item or {}) for item in records if isinstance(item, dict)]
    return []


def _iter_backtest_records(results: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    backtest_stage = dict(((results or {}).get("stages") or {}).get("backtest") or {})
    records: list[dict[str, Any]] = []
    for bucket_name in ("passed", "failed"):
        for item in list(backtest_stage.get(bucket_name) or []):
            if isinstance(item, dict):
                records.append(dict(item or {}))
    if records:
        return records
    gate_report = dict((results or {}).get("quality_gate") or (results or {}).get("gate_report") or {})
    gate_2 = dict(gate_report.get("gate_2") or {})
    for bucket_name in ("passed", "failed"):
        for item in list(gate_2.get(bucket_name) or []):
            if isinstance(item, dict):
                records.append(dict(item or {}))
    return records


def _build_scheduler_slo_summary(
    results: dict[str, Any],
    current_summary: Optional[dict[str, Any]],
    previous_summary: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    summary = dict(current_summary or {})
    previous = dict(previous_summary or {})
    alerts: list[dict[str, Any]] = []

    def _append_alert(code: str, severity: str, message: str, **payload: Any) -> None:
        alerts.append(
            {
                "code": str(code),
                "severity": str(severity),
                "message": str(message),
                **payload,
            }
        )

    factor_source_mode = _normalize_text(summary.get("factor_source_mode"))
    staleness_days = summary.get("governed_freshness_days")
    if staleness_days is None or factor_source_mode != "governed_candidate_pool":
        staleness_days = summary.get("factor_research_freshness_days")
    staleness_days = _safe_float(staleness_days)
    staleness_status = _governance_status(
        critical=bool(summary.get("factor_research_stale")) and staleness_days >= 5.0,
        warning=bool(summary.get("factor_research_stale")) or staleness_days >= 2.0,
    )
    if staleness_status != "healthy":
        _append_alert(
            "scheduler_staleness_high",
            "critical" if staleness_status == "critical" else "warning",
            "Factor research freshness drifted beyond the scheduler SLO.",
            staleness_days=round(staleness_days, 4),
            factor_source_mode=factor_source_mode or None,
        )

    autonomy_stage = dict((results.get("stages") or {}).get("autonomy") or {})
    autonomy_status_counts = {
        str(key): _safe_int(value)
        for key, value in dict(autonomy_stage.get("external_llm_status_counts") or {}).items()
    }
    fallback_components: dict[str, float] = {
        "factor_source_mode": 1.0 if factor_source_mode == "seed_fallback" else 0.0,
    }
    autonomy_total = sum(autonomy_status_counts.values())
    if autonomy_total > 0:
        fallback_components["autonomy_external_llm"] = _safe_ratio(
            autonomy_status_counts.get("fallback_only", 0),
            autonomy_total,
        )
    bulk_fallback_signals = [
        1.0 if summary.get("bulk_stock_matrix_universe_offset_fallback") else 0.0,
        1.0 if summary.get("bulk_stock_matrix_task_offset_fallback") else 0.0,
    ]
    if bulk_fallback_signals:
        fallback_components["bulk_cursor"] = round(
            sum(bulk_fallback_signals) / len(bulk_fallback_signals),
            4,
        )
    fallback_ratio = round(
        sum(fallback_components.values()) / max(len(fallback_components), 1),
        4,
    )
    fallback_status = _governance_status(
        critical=fallback_ratio >= 0.65,
        warning=fallback_ratio >= 0.25,
    )
    if fallback_status != "healthy":
        _append_alert(
            "scheduler_fallback_ratio_high",
            "critical" if fallback_status == "critical" else "warning",
            "Fallback paths are carrying too much of the scheduler pipeline.",
            ratio=fallback_ratio,
            components=fallback_components,
        )

    def _gate_rates(payload: dict[str, Any]) -> dict[str, float]:
        return {
            "gate_0": _safe_ratio(payload.get("gate_0_passed"), payload.get("candidates_spawned")),
            "pre_gate": _safe_ratio(payload.get("pre_gate_passed"), payload.get("gate_0_passed")),
            "gate_1": _safe_ratio(payload.get("gate_1_passed"), payload.get("pre_gate_passed")),
            "gate_2": _safe_ratio(payload.get("gate_2_passed"), payload.get("gate_2_input")),
            "gate_3": _safe_ratio(payload.get("gate_3_passed"), payload.get("gate_3_input")),
        }

    current_gate_rates = _gate_rates(summary)
    previous_gate_rates = _gate_rates(previous) if previous else {}
    gate_rate_deltas = {
        key: round(current_gate_rates.get(key, 0.0) - previous_gate_rates.get(key, 0.0), 4)
        for key in current_gate_rates
        if previous_gate_rates
    }
    gate_drift_value = round(max(abs(delta) for delta in gate_rate_deltas.values()), 4) if gate_rate_deltas else 0.0
    gate_drift_status = _governance_status(
        critical=gate_drift_value >= 0.3,
        warning=gate_drift_value >= 0.12,
    )
    if gate_drift_status != "healthy":
        _append_alert(
            "scheduler_gate_drift_high",
            "critical" if gate_drift_status == "critical" else "warning",
            "Gate conversion rates drifted sharply versus the previous run.",
            value=gate_drift_value,
            deltas=gate_rate_deltas,
        )

    current_refresh_ratio = _safe_float(
        dict(summary.get("incubation_summary") or {}).get("refresh_ratio", {}).get("ratio")
    )
    if current_refresh_ratio <= 0.0:
        current_refresh_ratio = _safe_ratio(
            summary.get("refresh_metrics_only_count"),
            summary.get("candidates_after_dedup"),
        )
    previous_refresh_ratio = _safe_float(
        dict(previous.get("incubation_summary") or {}).get("refresh_ratio", {}).get("ratio")
    )
    if previous_refresh_ratio <= 0.0:
        previous_refresh_ratio = _safe_ratio(
            previous.get("refresh_metrics_only_count"),
            previous.get("candidates_after_dedup"),
        )
    refresh_failed = bool(summary.get("factor_research_refresh_attempted")) and _normalize_text(
        summary.get("factor_research_refresh_status")
    ) not in {"success", "succeeded", "completed"}
    refresh_drift_value = abs(current_refresh_ratio - previous_refresh_ratio) if previous else 0.0
    if refresh_failed:
        refresh_drift_value = max(refresh_drift_value, 0.45)
    refresh_drift_value = round(refresh_drift_value, 4)
    refresh_drift_status = _governance_status(
        critical=refresh_drift_value >= 0.35,
        warning=refresh_drift_value >= 0.1,
    )
    if refresh_drift_status != "healthy":
        _append_alert(
            "scheduler_refresh_drift_high",
            "critical" if refresh_drift_status == "critical" else "warning",
            "Refresh behaviour drifted versus the previous run or the latest refresh failed.",
            value=refresh_drift_value,
            refresh_failed=refresh_failed,
            current_ratio=current_refresh_ratio,
            previous_ratio=previous_refresh_ratio,
        )

    planned_bulk = _safe_int(summary.get("planned_bulk_task_count"))
    selected_bulk = _safe_int(summary.get("selected_bulk_task_count"))
    configured_bulk_budget = max(
        _safe_int(summary.get("max_bulk_research_tasks")),
        _safe_int(summary.get("reserved_bulk_task_budget")),
    )
    selected_batch_count = _safe_int(summary.get("bulk_stock_matrix_selected_batch_count"))
    batch_count = _safe_int(summary.get("bulk_stock_matrix_batch_count"))
    budgeted_bulk_target = (
        min(planned_bulk, configured_bulk_budget) if planned_bulk > 0 and configured_bulk_budget > 0 else planned_bulk
    )
    bulk_fill_ratio = _safe_ratio(selected_bulk, budgeted_bulk_target) if budgeted_bulk_target > 0 else 1.0
    planner_batch_coverage_ratio = _safe_ratio(selected_batch_count, batch_count) if batch_count > 0 else 1.0
    bulk_imbalance_value = (
        round(
            max(0.0, 1.0 - bulk_fill_ratio),
            4,
        )
        if budgeted_bulk_target > 0
        else 0.0
    )
    bulk_imbalance_status = _governance_status(
        critical=budgeted_bulk_target > 0 and bulk_fill_ratio < 0.35,
        warning=budgeted_bulk_target > 0 and bulk_fill_ratio < 0.8,
    )
    if bulk_imbalance_status != "healthy":
        _append_alert(
            "bulk_queue_imbalance",
            "critical" if bulk_imbalance_status == "critical" else "warning",
            "Bulk stock matrix queue fill fell below the expected scheduler SLO.",
            value=bulk_imbalance_value,
            selected_bulk_task_count=selected_bulk,
            planned_bulk_task_count=planned_bulk,
            budgeted_bulk_task_target=budgeted_bulk_target,
            selected_batch_count=selected_batch_count,
            batch_count=batch_count,
        )

    warmup_status = _normalize_text(summary.get("warmup_status"))
    warmup_failed = _safe_int(summary.get("warmup_failed"))
    if warmup_status in {"failed", "partial"} or warmup_failed > 0:
        _append_alert(
            "scheduler_warmup_failed",
            "critical" if warmup_status == "failed" or warmup_failed > 0 else "warning",
            "Warmup did not complete cleanly before the run started.",
            warmup_status=warmup_status or None,
            warmup_failed=warmup_failed,
        )

    provider_health_status = _normalize_text(summary.get("factor_llm_provider_health_status"))
    provider_enabled = bool(summary.get("factor_llm_provider_enabled"))
    provider_ready = bool(summary.get("factor_llm_provider_ready"))
    external_llm_status = _normalize_text(summary.get("external_llm_status"))
    provider_degraded = (
        provider_health_status in {"degraded", "failed", "error"}
        or (provider_enabled and not provider_ready)
        or external_llm_status in {"failed", "partial"}
    )
    if provider_degraded:
        _append_alert(
            "factor_provider_degraded",
            "critical"
            if provider_health_status in {"failed", "error"} or external_llm_status == "failed"
            else "warning",
            "Provider health degraded during the scheduler run.",
            factor_llm_provider_health_status=provider_health_status or None,
            factor_llm_provider_ready=provider_ready,
            external_llm_status=external_llm_status or None,
        )

    governed_pool_active = bool(summary.get("governed_candidate_pool_active"))
    governed_blocked_ratio = _safe_float(summary.get("governed_blocked_ratio"))
    if not governed_pool_active or governed_blocked_ratio >= 0.5:
        _append_alert(
            "governed_pool_blocked",
            "critical" if (not governed_pool_active) or governed_blocked_ratio >= 0.75 else "warning",
            "Governed candidate pool is unavailable or heavily blocked.",
            governed_candidate_pool_active=governed_pool_active,
            governed_blocked_ratio=round(governed_blocked_ratio, 4),
            factor_source_mode=factor_source_mode or None,
        )
    governed_pending_ratio = _safe_float(summary.get("governed_pending_ratio"))
    if governed_pool_active and governed_pending_ratio >= 0.5:
        _append_alert(
            "governed_pool_promotion_backlog",
            "warning",
            "A large share of candidates remain pending promotion into the governed active pool.",
            governed_pending_ratio=round(governed_pending_ratio, 4),
            governed_pending_candidate_count=_safe_int(summary.get("governed_pending_candidate_count")),
            governed_source_candidate_count=_safe_int(summary.get("governed_source_candidate_count")),
        )

    overall_status = "healthy"
    if any(str(item.get("severity")) == "critical" for item in alerts):
        overall_status = "critical"
    elif alerts:
        overall_status = "warning"

    return {
        "status": overall_status,
        "alert_count": len(alerts),
        "alert_codes": [str(item.get("code")) for item in alerts],
        "alerts": alerts,
        "staleness": {
            "status": staleness_status,
            "days": round(staleness_days, 4),
            "factor_source_mode": factor_source_mode or None,
        },
        "fallback_ratio": {
            "status": fallback_status,
            "ratio": fallback_ratio,
            "components": fallback_components,
        },
        "gate_drift": {
            "status": gate_drift_status,
            "value": gate_drift_value,
            "current_rates": current_gate_rates,
            "previous_rates": previous_gate_rates,
            "deltas": gate_rate_deltas,
        },
        "refresh_drift": {
            "status": refresh_drift_status,
            "value": refresh_drift_value,
            "current_ratio": round(current_refresh_ratio, 4),
            "previous_ratio": round(previous_refresh_ratio, 4),
            "refresh_failed": refresh_failed,
        },
        "bulk_queue_imbalance": {
            "status": bulk_imbalance_status,
            "value": bulk_imbalance_value,
            "bulk_fill_ratio": round(bulk_fill_ratio, 4),
            "budgeted_bulk_task_target": budgeted_bulk_target,
            "planner_batch_coverage_ratio": round(planner_batch_coverage_ratio, 4),
            "selected_bulk_task_count": selected_bulk,
            "planned_bulk_task_count": planned_bulk,
            "selected_batch_count": selected_batch_count,
            "batch_count": batch_count,
        },
        "governed_pool_promotion_backlog": {
            "status": ("warning" if governed_pool_active and governed_pending_ratio >= 0.5 else "healthy"),
            "governed_pending_ratio": round(governed_pending_ratio, 4),
            "governed_pending_candidate_count": _safe_int(summary.get("governed_pending_candidate_count")),
            "governed_source_candidate_count": _safe_int(summary.get("governed_source_candidate_count")),
        },
    }


def _build_factory_architecture_review(
    results: dict[str, Any],
    current_summary: Optional[dict[str, Any]],
    previous_summary: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    del current_summary
    previous = dict(previous_summary or {})
    strategy_records = _iter_strategy_records(results)
    backtest_records = _iter_backtest_records(results)

    contract_issues: list[dict[str, Any]] = []
    contract_consistent_count = 0
    contract_missing_count = 0
    for record in strategy_records:
        strategy_id = str(record.get("strategy_id") or record.get("name") or "unknown")
        contract_hash = str(record.get("candidate_contract_hash") or "").strip()
        contract_snapshot = dict(record.get("candidate_contract_snapshot") or {})
        if not contract_hash or not contract_snapshot:
            contract_missing_count += 1
            contract_issues.append(
                {
                    "strategy_id": strategy_id,
                    "issue": "missing_candidate_contract",
                }
            )
            continue
        recomputed_hash = build_candidate_contract_hash(contract=contract_snapshot)
        if recomputed_hash == contract_hash:
            contract_consistent_count += 1
            continue
        contract_issues.append(
            {
                "strategy_id": strategy_id,
                "issue": "candidate_contract_hash_mismatch",
                "candidate_contract_hash": contract_hash,
                "recomputed_contract_hash": recomputed_hash,
            }
        )

    validation_issues: list[dict[str, Any]] = []
    validation_consistent_count = 0
    validation_missing_count = 0
    validation_total_count = 0
    for index, record in enumerate(backtest_records, 1):
        payload = dict(record.get("backtest_result") or record or {})
        candidate_hash = str(payload.get("candidate_contract_hash") or "").strip()
        tested_hash = str(payload.get("tested_object_hash") or "").strip()
        if not candidate_hash and not tested_hash:
            continue
        validation_total_count += 1
        if not candidate_hash or not tested_hash:
            validation_missing_count += 1
            validation_issues.append(
                {
                    "record": index,
                    "issue": "missing_tested_object_hash",
                    "candidate_contract_hash": candidate_hash or None,
                    "tested_object_hash": tested_hash or None,
                }
            )
            continue
        validation_consistent_count += 1

    admission_issues: list[dict[str, Any]] = []
    admission_consistent_count = 0
    for record in strategy_records:
        strategy_id = str(record.get("strategy_id") or record.get("name") or "unknown")
        admission_stage = _normalize_text(record.get("admission_stage"))
        action_type = _normalize_text(record.get("submission_action_type"))
        submission_lane = _normalize_text(record.get("submission_lane"))
        passed = bool(record.get("passed"))
        live_candidate_ready = bool(record.get("live_candidate_ready"))
        live_review_ready = bool(record.get("live_review_ready"))
        direct_trade_candidate = bool(record.get("direct_trade_candidate"))
        pool_admission_applied = bool(record.get("pool_admission_applied"))
        admission_block_reasons = list(record.get("admission_block_reasons") or [])

        record_issues: list[str] = []
        if pool_admission_applied and action_type != "pool_admission":
            record_issues.append("pool_admission_action_mismatch")
        if pool_admission_applied and admission_stage != "live":
            record_issues.append("pool_admission_stage_mismatch")
        if pool_admission_applied and admission_block_reasons:
            record_issues.append("pool_admission_has_blockers")
        if admission_stage == "live" and not live_candidate_ready:
            record_issues.append("live_stage_without_live_candidate")
        if action_type in {"pool_admission", "runtime_review"} and not (
            live_candidate_ready or live_review_ready or direct_trade_candidate
        ):
            record_issues.append("live_ready_action_without_live_ready_candidate")
        if submission_lane == "live_ready_review" and not (
            live_candidate_ready or live_review_ready or direct_trade_candidate
        ):
            record_issues.append("live_ready_lane_without_live_ready_candidate")
        if not passed and pool_admission_applied:
            record_issues.append("failed_candidate_pool_admitted")
        if record_issues:
            admission_issues.append(
                {
                    "strategy_id": strategy_id,
                    "issues": record_issues,
                    "admission_stage": admission_stage or None,
                    "submission_action_type": action_type or None,
                    "submission_lane": submission_lane or None,
                }
            )
        else:
            admission_consistent_count += 1

    def _category_payload(
        *,
        total: int,
        consistent: int,
        missing: int,
        issues: list[dict[str, Any]],
    ) -> dict[str, Any]:
        mismatch_count = len(issues)
        return {
            "status": _governance_status(
                critical=mismatch_count > 0,
                warning=missing > 0,
                available=total > 0,
            ),
            "total_count": total,
            "consistent_count": consistent,
            "missing_count": missing,
            "mismatch_count": mismatch_count,
            "issues": issues[:8],
        }

    categories = {
        "contract_consistency": _category_payload(
            total=len(strategy_records),
            consistent=contract_consistent_count,
            missing=contract_missing_count,
            issues=contract_issues,
        ),
        "validation_object_consistency": _category_payload(
            total=validation_total_count,
            consistent=validation_consistent_count,
            missing=validation_missing_count,
            issues=validation_issues,
        ),
        "admission_consistency": _category_payload(
            total=len(strategy_records),
            consistent=admission_consistent_count,
            missing=0,
            issues=admission_issues,
        ),
    }

    current_week = _iso_week_label((results or {}).get("completed_at") or (results or {}).get("started_at"))
    previous_review = dict(previous.get("architecture_review") or {})
    previous_review_week = str(previous_review.get("review_week") or "").strip() or None
    cadence_due = previous_review_week != current_week

    overall_status = "healthy"
    category_statuses = {payload.get("status") for payload in categories.values()}
    if "critical" in category_statuses:
        overall_status = "attention_required"
    elif "warning" in category_statuses:
        overall_status = "warning"
    elif category_statuses == {"unavailable"}:
        overall_status = "unavailable"

    return {
        "status": overall_status,
        "review_week": current_week,
        "previous_review_week": previous_review_week,
        "cadence_due": cadence_due,
        "generated_at": (results or {}).get("completed_at") or datetime.now(_MARKET_TIMEZONE).isoformat(),
        "categories": categories,
        "strategy_record_count": len(strategy_records),
        "validation_record_count": validation_total_count,
    }


def attach_runtime_governance(
    results: dict[str, Any],
    *,
    previous_result: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    summary = dict(results.get("summary") or {})
    previous_summary = dict((previous_result or {}).get("summary") or {})
    summary["scheduler_slo"] = _build_scheduler_slo_summary(
        results,
        summary,
        previous_summary=previous_summary,
    )
    summary["architecture_review"] = _build_factory_architecture_review(
        results,
        summary,
        previous_summary=previous_summary,
    )
    results["summary"] = summary
    return results
