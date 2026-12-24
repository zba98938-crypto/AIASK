"""Shared strategy reporting: NAV calculation, state management, quality report, incubation overview."""
from __future__ import annotations


import asyncio
import logging
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Optional

from strategy_factory.api import QUALITY_GATE_THRESHOLDS
from strategy_factory.api.quality_reporting import (
    build_quality_report as _shared_build_quality_report,
    maybe_grant_provisional_incubation as _shared_maybe_grant_provisional_incubation,
    normalize_quality_gate_result as _shared_normalize_quality_gate_result,
    quality_gate_reason_code as _shared_quality_gate_reason_code,
)

from .common import metric_bucket_value
from .incubation import get_latest_quality_report, list_quality_reports
from .overview import build_incubation_overview
from .report_metrics import (
    _grade_rates,
    _is_raw_b_or_above as _is_raw_b_or_above,
    _mean as _mean,
    _normalized_text as _normalized_text,
    _percentile,
    _rate,
    _safe_float,
)
from .quality_panels import (
    _FACTORY_GENERATION_LANE_SORT_ORDER as _FACTORY_GENERATION_LANE_SORT_ORDER,
    _brief_holding_bucket as _brief_holding_bucket,
    _brief_target_universe_key as _brief_target_universe_key,
    _build_family_quality_panel,
    _build_generation_lane_quality_panel,
    _extract_generation_lane as _extract_generation_lane,
    _high_confidence_mapping as _high_confidence_mapping,
    _high_confidence_text as _high_confidence_text,
    _resolve_confidence_contract_status as _resolve_confidence_contract_status,
    _resolve_evidence_alignment_status as _resolve_evidence_alignment_status,
    _summarize_factory_submission_briefs,
    _summarize_high_confidence_quality,
)
from .run_diagnostics import (
    _append_numeric as _append_numeric,
    _extract_factory_run_readiness_snapshot as _extract_factory_run_readiness_snapshot,
    _extract_run_metric_or_stage_value as _extract_run_metric_or_stage_value,
    _extract_run_metric_value as _extract_run_metric_value,
    _is_evidence_debt_reason_code as _is_evidence_debt_reason_code,
    _is_governed_reason_code as _is_governed_reason_code,
    _normalize_count_map as _normalize_count_map,
    _normalize_reason_codes as _normalize_reason_codes,
    _top_named_counts as _top_named_counts,
    _top_reason_counts as _top_reason_counts,
    build_factory_recent_run_diagnostics as build_factory_recent_run_diagnostics,
)
from .incubation_blockers import (
    _FORMAL_BLOCKER_ACTIONS as _FORMAL_BLOCKER_ACTIONS,
    _FORMAL_BLOCKER_CANONICAL as _FORMAL_BLOCKER_CANONICAL,
    _FORMAL_BLOCKER_LABELS as _FORMAL_BLOCKER_LABELS,
    _canonical_formal_blocker as _canonical_formal_blocker,
    _formal_blocker_values_from as _formal_blocker_values_from,
    _top_formal_blockers as _top_formal_blockers,
    build_strict_incubation_blocker_summary as build_strict_incubation_blocker_summary,
)
from .run_contracts import (
    _FACTORY_SUMMARY_OBSERVABILITY_FIELDS,
    _build_capability_health_entry as _build_capability_health_entry,
    build_factory_capability_health as build_factory_capability_health,
    merge_factory_run_summary_observability,
    normalize_factory_run_detail_contract,
    normalize_factory_run_summary_contract,
)
from .state_machine import (
    LIFECYCLE_TRANSITIONS as LIFECYCLE_TRANSITIONS,
    normalize_status_alias,
    update_status,
    validate_transition,
)

logger = logging.getLogger(__name__)

_FACTORY_BASELINE_FORWARD_DAYS = (1, 5, 10, 20)
_FACTORY_GENERATION_LANE_DEFINITION = (
    "按持久化的 generator_mode / candidate_lane / quota_fill 证据切分生成层级；"
    "若 submitted 策略未保留 historical_guided 痕迹，L1 会并入 L0 规则层。"
)
# ── NAV calculation ──────────────────────────────────────────────────────────

async def compute_nav_series(db, strategy_id: str, max_points: int = 30) -> list:
    """Return paper-trading NAV; fall back to signal_forward_returns derived NAV."""
    try:
        if hasattr(db, "get_paper_account_by_strategy") and hasattr(db, "get_paper_nav_rows"):
            account = await db.get_paper_account_by_strategy(strategy_id)
            if account:
                nav_rows = await db.get_paper_nav_rows(account["id"], limit=max(max_points * 4, 60))
                if nav_rows:
                    nav = [
                        round(
                            float(row.get("total_value") or 0.0)
                            / max(float(account.get("initial_capital") or 1.0), 1.0),
                            4,
                        )
                        for row in reversed(nav_rows)
                    ]
                    if len(nav) > max_points:
                        step = max(1, len(nav) // max_points)
                        nav = nav[::step][:max_points]
                    return nav
        async with db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT ss.signal_date, ss.signal, sfr.actual_return
                FROM strategy_signals ss
                JOIN signal_forward_returns sfr ON sfr.signal_id = ss.id AND sfr.forward_days = 5
                WHERE ss.strategy_id = $1 AND ss.signal != 0
                ORDER BY ss.signal_date
                """,
                strategy_id,
            )
        if not rows:
            return []
        daily: dict = {}
        for r in rows:
            d = r["signal_date"]
            ret = float(r["actual_return"] or 0) * (1 if r["signal"] == 1 else -1)
            daily.setdefault(d, []).append(ret)
        nav = [1.0]
        for d in sorted(daily):
            avg = sum(daily[d]) / len(daily[d])
            nav.append(round(nav[-1] * (1 + avg), 4))
        if len(nav) > max_points:
            step = max(1, len(nav) // max_points)
            nav = nav[::step][:max_points]
        return nav
    except Exception:
        return []


# ── Lifecycle state management (imported from strategy_lifecycle_shared) ─────


# ── Quality report helpers ───────────────────────────────────────────────────

async def save_quality_report(db, strategy_id: str, report: dict, report_type: str = "submission") -> None:
    if hasattr(db, "save_strategy_quality_report"):
        await db.save_strategy_quality_report(strategy_id, report_type, report)


def is_factory_generated_strategy(strategy: Optional[dict]) -> bool:
    payload = dict(strategy or {})
    tags = {str(tag or "").strip().lower() for tag in list(payload.get("tags") or [])}
    author_id = str(payload.get("author_id") or "").strip().lower()
    source = str(payload.get("source") or "").strip().lower()
    if "factory" in tags or "auto_generated" in tags:
        return True
    if author_id == "strategy_factory":
        return True
    return source.startswith("strategy_factory")


async def build_factory_quality_baseline(
    db,
    *,
    latest_run: Optional[dict] = None,
    limit_per_status: int = 200,
) -> dict:
    captured_at = datetime.now(timezone.utc).isoformat()
    latest_run_summary = normalize_factory_run_summary_contract(latest_run or {})
    latest_run_submission_artifact = dict(latest_run_summary.get("submission_artifact") or {})
    latest_run_strategy_briefs = [
        dict(item or {})
        for item in list(latest_run_submission_artifact.get("strategy_briefs") or [])
        if isinstance(item, dict)
    ]
    latest_run_generation_lane_panel, latest_run_generation_mode_counts = (
        _build_generation_lane_quality_panel(latest_run_strategy_briefs)
    )
    latest_run_high_confidence = _summarize_high_confidence_quality(
        latest_run_strategy_briefs
    )
    latest_run_payload = {
        "run_id": str(latest_run_summary.get("run_id") or "").strip() or None,
        "status": str(latest_run_summary.get("status") or "").strip() or None,
        "started_at": latest_run_summary.get("started_at"),
        "completed_at": latest_run_summary.get("completed_at"),
        "candidates_spawned": int(latest_run_summary.get("candidates_spawned") or 0),
        "submitted": int(latest_run_summary.get("submitted") or 0),
        "research_only_count": int(latest_run_summary.get("research_only_count") or 0),
        "deferred_submission_count": int(latest_run_summary.get("deferred_submission_count") or 0),
        "validation_grade_distribution": dict(latest_run_summary.get("validation_grade_distribution") or {}),
        "raw_validation_grade_distribution": dict(
            latest_run_summary.get("raw_validation_grade_distribution")
            or latest_run_summary.get("validation_grade_distribution")
            or {}
        ),
        "effective_validation_grade_distribution": dict(
            latest_run_summary.get("effective_validation_grade_distribution")
            or latest_run_summary.get("validation_grade_distribution")
            or {}
        ),
        "raw_validation_total_score_mean": _safe_float(
            latest_run_summary.get("raw_validation_total_score_mean"),
            0.0,
        ),
        "raw_validation_total_score_p50": _safe_float(
            latest_run_summary.get("raw_validation_total_score_p50"),
            0.0,
        ),
        "raw_validation_total_score_p90": _safe_float(
            latest_run_summary.get("raw_validation_total_score_p90"),
            0.0,
        ),
        "raw_validation_a_rate": _safe_float(latest_run_summary.get("raw_validation_a_rate"), 0.0),
        "raw_validation_b_rate": _safe_float(latest_run_summary.get("raw_validation_b_rate"), 0.0),
        "raw_validation_c_rate": _safe_float(latest_run_summary.get("raw_validation_c_rate"), 0.0),
        "raw_validation_d_rate": _safe_float(latest_run_summary.get("raw_validation_d_rate"), 0.0),
        "strict_incubation_ready_count": int(
            latest_run_summary.get("strict_incubation_ready_count") or 0
        ),
        "strict_incubation_ready_rate": _safe_float(
            latest_run_summary.get("strict_incubation_ready_rate"),
            0.0,
        ),
        "live_candidate_ready_count": int(
            latest_run_summary.get("live_candidate_ready_count") or 0
        ),
        "live_candidate_ready_rate": _safe_float(
            latest_run_summary.get("live_candidate_ready_rate"),
            0.0,
        ),
        "raw_b_or_above_count": int(latest_run_summary.get("raw_b_or_above_count") or 0),
        "raw_b_or_above_rate": _safe_float(latest_run_summary.get("raw_b_or_above_rate"), 0.0),
        "strict_ready_given_raw_b_count": int(
            latest_run_summary.get("strict_ready_given_raw_b_count") or 0
        ),
        "strict_ready_given_raw_b_rate": _safe_float(
            latest_run_summary.get("strict_ready_given_raw_b_rate"),
            0.0,
        ),
        "live_ready_given_raw_b_count": int(
            latest_run_summary.get("live_ready_given_raw_b_count") or 0
        ),
        "live_ready_given_raw_b_rate": _safe_float(
            latest_run_summary.get("live_ready_given_raw_b_rate"),
            0.0,
        ),
        "validation_family_quality_panel": list(
            latest_run_summary.get("validation_family_quality_panel") or []
        ),
        "prediction_quality_distribution": dict(
            latest_run_summary.get("prediction_quality_distribution")
            or latest_run_high_confidence.get("prediction_quality_distribution")
            or {}
        ),
        "execution_quality_distribution": dict(
            latest_run_summary.get("execution_quality_distribution")
            or latest_run_high_confidence.get("execution_quality_distribution")
            or {}
        ),
        "evidence_alignment_distribution": dict(
            latest_run_summary.get("evidence_alignment_distribution")
            or latest_run_high_confidence.get("evidence_alignment_distribution")
            or {}
        ),
        "confidence_contract_ready_rate": _safe_float(
            latest_run_summary.get("confidence_contract_ready_rate"),
            latest_run_high_confidence.get("confidence_contract_ready_rate") or 0.0,
        ),
        "generation_lane_definition": _FACTORY_GENERATION_LANE_DEFINITION,
        "generation_lane_quality_panel": latest_run_generation_lane_panel,
        "generation_mode_counts": latest_run_generation_mode_counts,
        "external_llm_provider_health_status": latest_run_summary.get("external_llm_provider_health_status"),
        "external_llm_provider_control_mode": latest_run_summary.get("external_llm_provider_control_mode"),
    }

    if not hasattr(db, "list_strategies"):
        return {
            "contract_version": "strategy_factory.quality_baseline.v1",
            "captured_at": captured_at,
            "latest_run": latest_run_payload,
            "submitted_strategy_cohort": {
                "statuses": ["submitted", "incubating", "listed"],
                "factory_strategy_count": 0,
                "status_counts": {},
                "validation_grade_distribution": {},
                "raw_validation_grade_distribution": {},
                "effective_validation_grade_distribution": {},
                "raw_validation_total_score_mean": 0.0,
                "raw_validation_total_score_p50": 0.0,
                "raw_validation_total_score_p90": 0.0,
                "raw_validation_a_rate": 0.0,
                "raw_validation_b_rate": 0.0,
                "raw_validation_c_rate": 0.0,
                "raw_validation_d_rate": 0.0,
                "zero_signal_count": 0,
                "zero_signal_rate": 0.0,
                "forward_coverage_count": 0,
                "forward_coverage_rate": 0.0,
                "promotion_ready_count": 0,
                "promotion_ready_rate": 0.0,
                "quality_passed_count": 0,
                "quality_pass_rate": 0.0,
                "baseline_forward_days": list(_FACTORY_BASELINE_FORWARD_DAYS),
                "quality_report_missing_count": 0,
                "zero_signal_definition": "raw_signal_count <= 0",
                "forward_coverage_definition": "observed all baseline forward days",
                "strict_incubation_ready_count": 0,
                "strict_incubation_ready_rate": 0.0,
                "live_candidate_ready_count": 0,
                "live_candidate_ready_rate": 0.0,
                "live_gate_ready_count": 0,
                "live_gate_ready_rate": 0.0,
                "raw_b_or_above_count": 0,
                "raw_b_or_above_rate": 0.0,
                "strict_ready_given_raw_b_count": 0,
                "strict_ready_given_raw_b_rate": 0.0,
                "live_ready_given_raw_b_count": 0,
                "live_ready_given_raw_b_rate": 0.0,
                "strict_live_alignment_gap_count": 0,
                "strict_live_alignment_gap_rate": 0.0,
                "strict_live_alignment_status_counts": {},
                "validation_grade_d_strict_incubation_pass_count": 0,
                "validation_grade_d_strict_incubation_pass_rate": 0.0,
                "validation_grade_d_promotion_ready_count": 0,
                "validation_grade_d_promotion_ready_rate": 0.0,
                "validation_family_quality_panel": [],
                "prediction_quality_distribution": {},
                "execution_quality_distribution": {},
                "evidence_alignment_distribution": {},
                "confidence_contract_ready_rate": 0.0,
                "generation_lane_definition": _FACTORY_GENERATION_LANE_DEFINITION,
                "generation_lane_quality_panel": [],
                "generation_mode_counts": {},
            },
        }

    cohort_statuses = ("submitted", "incubating", "listed")
    listed_rows, incubating_rows, submitted_rows = await asyncio.gather(
        db.list_strategies("listed", limit=limit_per_status),
        db.list_strategies("incubating", limit=limit_per_status),
        db.list_strategies("submitted", limit=limit_per_status),
    )
    strategies_by_id: dict[str, dict] = {}
    status_counts: dict[str, int] = {}
    for row in [*submitted_rows, *incubating_rows, *listed_rows]:
        strategy = dict(row or {})
        strategy_id = str(strategy.get("id") or "").strip()
        if not strategy_id or not is_factory_generated_strategy(strategy):
            continue
        strategies_by_id[strategy_id] = strategy
        status_key = normalize_status_alias(strategy.get("status"))
        status_counts[status_key] = status_counts.get(status_key, 0) + 1

    cohort = list(strategies_by_id.values())
    overviews = await asyncio.gather(
        *(build_incubation_overview(db, strategy) for strategy in cohort),
        return_exceptions=True,
    )
    validation_grade_distribution: dict[str, int] = {}
    raw_validation_grade_distribution: dict[str, int] = {}
    effective_validation_grade_distribution: dict[str, int] = {}
    raw_validation_total_scores: list[float] = []
    zero_signal_count = 0
    forward_coverage_count = 0
    promotion_ready_count = 0
    quality_passed_count = 0
    quality_report_missing_count = 0
    strict_incubation_ready_count = 0
    live_gate_ready_count = 0
    raw_b_or_above_count = 0
    strict_ready_given_raw_b_count = 0
    live_ready_given_raw_b_count = 0
    strict_live_alignment_gap_count = 0
    strict_live_alignment_status_counts: dict[str, int] = {}
    validation_grade_d_strict_incubation_pass_count = 0
    validation_grade_d_promotion_ready_count = 0
    processed_count = 0
    cohort_records: list[dict[str, Any]] = []

    for strategy, overview in zip(cohort, overviews):
        if isinstance(overview, Exception):
            logger.warning("factory quality baseline skipped strategy due to overview error: %s", overview)
            continue
        cohort_records.append(
            {
                **dict(strategy or {}),
                **dict(overview or {}),
                "params": dict(strategy.get("params") or {}),
                "tags": list(strategy.get("tags") or []),
            }
        )
        processed_count += 1
        validation_grade = str(overview.get("validation_grade") or "UNKNOWN").strip().upper()
        raw_validation_grade = str(
            overview.get("raw_validation_grade") or validation_grade or "UNKNOWN"
        ).strip().upper()
        effective_validation_grade = str(
            overview.get("effective_validation_grade") or validation_grade or "UNKNOWN"
        ).strip().upper()
        validation_grade_distribution[validation_grade] = (
            validation_grade_distribution.get(validation_grade, 0) + 1
        )
        raw_validation_grade_distribution[raw_validation_grade] = (
            raw_validation_grade_distribution.get(raw_validation_grade, 0) + 1
        )
        effective_validation_grade_distribution[effective_validation_grade] = (
            effective_validation_grade_distribution.get(effective_validation_grade, 0) + 1
        )
        if overview.get("raw_validation_total_score") is not None:
            raw_validation_total_scores.append(_safe_float(overview.get("raw_validation_total_score")))
        raw_signal_count = int(overview.get("raw_signal_count") or overview.get("total_signals") or 0)
        if raw_signal_count <= 0:
            zero_signal_count += 1
        observed_forward_days = {
            int(item)
            for item in list(overview.get("observed_forward_days") or [])
            if str(item).strip()
        }
        if set(_FACTORY_BASELINE_FORWARD_DAYS).issubset(observed_forward_days):
            forward_coverage_count += 1
        if overview.get("promotion_ready"):
            promotion_ready_count += 1
        if overview.get("quality_passed"):
            quality_passed_count += 1
        strict_ready = overview.get("strict_incubation_ready") is True
        live_ready = overview.get("live_candidate_ready") is True
        if strict_ready:
            strict_incubation_ready_count += 1
        if live_ready:
            live_gate_ready_count += 1
        if raw_validation_grade in {"A", "B"}:
            raw_b_or_above_count += 1
            if strict_ready:
                strict_ready_given_raw_b_count += 1
            if live_ready:
                live_ready_given_raw_b_count += 1
        if overview.get("strict_live_alignment_gap"):
            strict_live_alignment_gap_count += 1
        alignment_status = str(overview.get("strict_live_alignment_status") or "").strip().lower()
        if alignment_status:
            strict_live_alignment_status_counts[alignment_status] = (
                strict_live_alignment_status_counts.get(alignment_status, 0) + 1
            )
        if raw_validation_grade == "D" and overview.get("strict_incubation_ready") is True:
            validation_grade_d_strict_incubation_pass_count += 1
        if raw_validation_grade == "D" and overview.get("promotion_ready"):
            validation_grade_d_promotion_ready_count += 1
        if validation_grade == "UNKNOWN":
            quality_report_missing_count += 1

    denominator = max(processed_count, 1)
    family_quality_panel = _build_family_quality_panel(cohort_records)
    generation_lane_quality_panel, generation_mode_counts = _build_generation_lane_quality_panel(
        cohort_records
    )
    cohort_high_confidence = _summarize_high_confidence_quality(cohort_records)
    return {
        "contract_version": "strategy_factory.quality_baseline.v1",
        "captured_at": captured_at,
        "latest_run": latest_run_payload,
        "submitted_strategy_cohort": {
            "statuses": list(cohort_statuses),
            "factory_strategy_count": processed_count,
            "status_counts": status_counts,
            "validation_grade_distribution": validation_grade_distribution,
            "raw_validation_grade_distribution": raw_validation_grade_distribution,
            "effective_validation_grade_distribution": effective_validation_grade_distribution,
            "raw_validation_total_score_mean": round(
                sum(raw_validation_total_scores) / len(raw_validation_total_scores),
                4,
            ) if raw_validation_total_scores else 0.0,
            "raw_validation_total_score_p50": _percentile(raw_validation_total_scores, 0.5),
            "raw_validation_total_score_p90": _percentile(raw_validation_total_scores, 0.9),
            **_grade_rates(raw_validation_grade_distribution, processed_count),
            "zero_signal_count": zero_signal_count,
            "zero_signal_rate": round(zero_signal_count / denominator, 4) if processed_count else 0.0,
            "forward_coverage_count": forward_coverage_count,
            "forward_coverage_rate": round(forward_coverage_count / denominator, 4) if processed_count else 0.0,
            "promotion_ready_count": promotion_ready_count,
            "promotion_ready_rate": round(promotion_ready_count / denominator, 4) if processed_count else 0.0,
            "quality_passed_count": quality_passed_count,
            "quality_pass_rate": round(quality_passed_count / denominator, 4) if processed_count else 0.0,
            "strict_incubation_ready_count": strict_incubation_ready_count,
            "strict_incubation_ready_rate": round(strict_incubation_ready_count / denominator, 4) if processed_count else 0.0,
            "live_candidate_ready_count": live_gate_ready_count,
            "live_candidate_ready_rate": round(live_gate_ready_count / denominator, 4) if processed_count else 0.0,
            "live_gate_ready_count": live_gate_ready_count,
            "live_gate_ready_rate": round(live_gate_ready_count / denominator, 4) if processed_count else 0.0,
            "raw_b_or_above_count": raw_b_or_above_count,
            "raw_b_or_above_rate": round(raw_b_or_above_count / denominator, 4) if processed_count else 0.0,
            "strict_ready_given_raw_b_count": strict_ready_given_raw_b_count,
            "strict_ready_given_raw_b_rate": _rate(
                strict_ready_given_raw_b_count,
                raw_b_or_above_count,
            ),
            "live_ready_given_raw_b_count": live_ready_given_raw_b_count,
            "live_ready_given_raw_b_rate": _rate(
                live_ready_given_raw_b_count,
                raw_b_or_above_count,
            ),
            "strict_live_alignment_gap_count": strict_live_alignment_gap_count,
            "strict_live_alignment_gap_rate": round(strict_live_alignment_gap_count / denominator, 4) if processed_count else 0.0,
            "strict_live_alignment_status_counts": strict_live_alignment_status_counts,
            "validation_grade_d_strict_incubation_pass_count": validation_grade_d_strict_incubation_pass_count,
            "validation_grade_d_strict_incubation_pass_rate": round(
                validation_grade_d_strict_incubation_pass_count / denominator,
                4,
            ) if processed_count else 0.0,
            "validation_grade_d_promotion_ready_count": validation_grade_d_promotion_ready_count,
            "validation_grade_d_promotion_ready_rate": round(
                validation_grade_d_promotion_ready_count / denominator,
                4,
            ) if processed_count else 0.0,
            "validation_family_quality_panel": family_quality_panel,
            "prediction_quality_distribution": dict(
                cohort_high_confidence.get("prediction_quality_distribution") or {}
            ),
            "execution_quality_distribution": dict(
                cohort_high_confidence.get("execution_quality_distribution") or {}
            ),
            "evidence_alignment_distribution": dict(
                cohort_high_confidence.get("evidence_alignment_distribution") or {}
            ),
            "confidence_contract_ready_rate": _safe_float(
                cohort_high_confidence.get("confidence_contract_ready_rate"),
                0.0,
            ),
            "generation_lane_definition": _FACTORY_GENERATION_LANE_DEFINITION,
            "generation_lane_quality_panel": generation_lane_quality_panel,
            "generation_mode_counts": generation_mode_counts,
            "baseline_forward_days": list(_FACTORY_BASELINE_FORWARD_DAYS),
            "quality_report_missing_count": quality_report_missing_count,
            "zero_signal_definition": "raw_signal_count <= 0",
            "forward_coverage_definition": "observed all baseline forward days",
        },
    }


# metric_bucket_value imported from strategy_lifecycle_shared


def normalize_time_filter(value: Any, *, is_end: bool = False) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) == 10:
        dt = datetime.fromisoformat(text)
        if is_end:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        else:
            dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off", ""}:
        return False
    return default


def quality_gate_reason_code(reason: str) -> str:
    return _shared_quality_gate_reason_code(reason)


def normalize_quality_gate_result(result: Optional[dict]) -> dict:
    return _shared_normalize_quality_gate_result(result)


def is_factory_ai_prototype_strategy(strategy: Optional[dict]) -> bool:
    payload = dict(strategy or {})
    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    tags = {str(tag).strip().lower() for tag in list(payload.get("tags") or [])}
    if "factory" not in tags and "auto_generated" not in tags:
        return False
    if "external_llm" in tags or "ai_generated" in tags:
        return True
    return strategy_type == "dsl_rule"


def has_only_statistical_gate_failures(gate_result: Optional[dict]) -> bool:
    gate = normalize_quality_gate_result(gate_result)
    codes = list(gate.get("reason_codes") or [])
    if not codes:
        return False
    allowed_prefixes = (
        "walk_forward_ic_ir",
        "purged_k_fold_ic",
        "bootstrap_ci_lower",
        "parameter_sensitivity",
        "multi_period_ic",
    )
    return all(any(str(code).startswith(prefix) for prefix in allowed_prefixes) for code in codes)


def safe_metric_value(payload: Optional[dict], *keys: str) -> float:
    data = dict(payload or {})
    for key in keys:
        if key in data and data.get(key) is not None:
            try:
                return float(data.get(key) or 0.0)
            except Exception as _swallowed:
                logger.warning("packages/akshare-mcp/src/akshare_mcp/tools/managers/strategy_mgr_helpers.py:1230: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                return 0.0
    return 0.0


def _count_statistical_checks_passed(gate: dict) -> tuple[int, list[str], list[str]]:
    """统计质量门 5 项统计检查中通过了几项，返回 (通过数, 通过项列表, 失败项列表)。"""
    check_map = {
        "walk_forward_ic_ir": ("wf_ic_ir", QUALITY_GATE_THRESHOLDS["walk_forward_ic_ir_min"], ">="),
        "purged_kfold_ic": ("pkf_ic", QUALITY_GATE_THRESHOLDS["purged_kfold_ic_min"], ">="),
        "bootstrap_ci_lower": ("bootstrap_ci_lower", QUALITY_GATE_THRESHOLDS["bootstrap_ci_lower_min"], ">="),
        "param_sensitivity": ("param_sensitivity", QUALITY_GATE_THRESHOLDS["param_sensitivity_max"], "<="),
    }
    passed_checks: list[str] = []
    failed_checks: list[str] = []
    for check_name, (key, threshold, op) in check_map.items():
        value = gate.get(key)
        if value is None:
            failed_checks.append(check_name)
            continue
        try:
            val = float(value)
        except (TypeError, ValueError):
            failed_checks.append(check_name)
            continue
        if op == ">=" and val >= threshold:
            passed_checks.append(check_name)
        elif op == "<=" and val <= threshold:
            passed_checks.append(check_name)
        else:
            failed_checks.append(check_name)

    # 5th check: multi-period robustness (from period_robustness dict in gate)
    pr = gate.get("period_robustness") or {}
    first_ic = pr.get("first_half_ic")
    second_ic = pr.get("second_half_ic")
    if first_ic is not None and second_ic is not None:
        try:
            f_ic, s_ic = float(first_ic), float(second_ic)
            direction_consistent = not (f_ic > 0.01 and s_ic < -0.01) and not (f_ic < -0.01 and s_ic > 0.01)
            both_non_negative = f_ic >= -0.02 and s_ic >= -0.02
            if both_non_negative and direction_consistent:
                passed_checks.append("multi_period_robustness")
            else:
                failed_checks.append("multi_period_robustness")
        except (TypeError, ValueError):
            failed_checks.append("multi_period_robustness")
    else:
        # Data not available — treat as not checked (don't count as failed)
        pass

    return len(passed_checks), passed_checks, failed_checks


# 临时孵化要求至少通过的统计检查项数（5 项中至少通过 2 项）
PROVISIONAL_MIN_STATISTICAL_CHECKS_PASSED = 2


def maybe_grant_provisional_incubation(
    strategy: Optional[dict],
    quality_gate: Optional[dict],
    *,
    validation_report: Optional[dict] = None,
    risk_report: Optional[dict] = None,
    backtest_metrics: Optional[dict] = None,
) -> dict:
    """Provisional incubation decision, single-sourced from strategy-factory.

    The factory implementation is fail-closed: missing required metrics are
    denied and explicit zeros are preserved. The local 0.0-default copy was
    removed - it treated "no backtest data" as "zero drawdown" and could let
    unmeasured risk pass the ceilings.
    """
    return _shared_maybe_grant_provisional_incubation(
        strategy,
        quality_gate,
        validation_report=validation_report,
        risk_report=risk_report,
        backtest_metrics=backtest_metrics,
    )


def build_quality_report(
    strategy_id: str,
    strategy_type: Optional[str],
    quality_gate: Optional[dict],
    validation_report: Optional[dict],
    risk_report: Optional[dict],
    dedup_report: Optional[dict],
    backtest_metrics: Optional[dict],
    snapshot: Optional[dict],
    status_after_review: Optional[str],
    review_source: str,
    report_type: str,
    spawn_reason: Optional[str] = None,
    submission_audit: Optional[dict] = None,
) -> dict:
    return _shared_build_quality_report(
        strategy_id=strategy_id,
        strategy_type=strategy_type,
        quality_gate=quality_gate,
        validation_report=validation_report,
        risk_report=risk_report,
        dedup_report=dedup_report,
        backtest_metrics=backtest_metrics,
        snapshot=snapshot,
        status_after_review=status_after_review,
        review_source=review_source,
        report_type=report_type,
        spawn_reason=spawn_reason,
        submission_audit=submission_audit,
    )


def normalize_quality_report_contract(
    report: Optional[dict],
    *,
    strategy_id: Optional[str] = None,
    strategy_type: Optional[str] = None,
    default_review_source: str = "strategy_manager.review_report",
) -> dict:
    raw = dict(report or {})
    if not raw:
        return {}

    summary = dict(raw.get("summary") or {})
    quality_gate = dict(raw.get("quality_gate") or {})
    validation_profile = dict(raw.get("validation_profile") or {})
    run_correction = dict(raw.get("run_correction") or {})
    attempt_adjustment = dict(raw.get("attempt_adjustment") or {})
    backtest_metrics = dict(raw.get("backtest_metrics") or {})

    mirrored_backtest_fields = (
        "constraint_check",
        "event_window_config",
        "event_window_metrics",
        "position_assumption",
        "cost_assumptions",
        "explicit_cost_breakdown",
        "implicit_cost_breakdown",
        "tradability_summary",
        "capacity_summary",
        "implementation_shortfall_model_source",
        "implementation_shortfall_components",
        "backtest_assumptions",
    )
    for field_name in mirrored_backtest_fields:
        if backtest_metrics.get(field_name) in (None, "", [], {}) and raw.get(field_name) not in (None, "", [], {}):
            backtest_metrics[field_name] = deepcopy(raw.get(field_name))

    if quality_gate.get("attempt_adjustment") in (None, "", [], {}) and attempt_adjustment:
        quality_gate["attempt_adjustment"] = attempt_adjustment
    if not quality_gate.get("primary_validation_layer"):
        quality_gate["primary_validation_layer"] = (
            summary.get("primary_validation_layer")
            or validation_profile.get("primary_validation_layer")
        )
    if not quality_gate.get("profile"):
        quality_gate["profile"] = validation_profile.get("profile")
    if not quality_gate.get("validation_focus"):
        quality_gate["validation_focus"] = validation_profile.get("validation_focus")
    run_correction_key_map = {
        "mode": "run_correction_mode",
        "raw_sharpe_proxy": "raw_sharpe_proxy",
        "deflated_sharpe_proxy": "deflated_sharpe_proxy",
        "pbo_proxy": "pbo_proxy",
        "reality_check_pvalue_proxy": "reality_check_pvalue_proxy",
        "spa_pvalue_proxy": "spa_pvalue_proxy",
        "multiple_testing_mode": "multiple_testing_mode",
        "deflated_sharpe_ratio": "deflated_sharpe_ratio",
        "deflated_sharpe_reference_sharpe": "deflated_sharpe_reference_sharpe",
        "deflated_sharpe_effective_trials": "deflated_sharpe_effective_trials",
        "pbo": "pbo",
        "white_reality_check_pvalue": "white_reality_check_pvalue",
        "hansen_spa_pvalue": "hansen_spa_pvalue",
        "multiple_testing": "multiple_testing",
    }
    for source_key, target_key in run_correction_key_map.items():
        if quality_gate.get(target_key) in (None, "", [], {}) and run_correction.get(source_key) not in (None, "", [], {}):
            quality_gate[target_key] = deepcopy(run_correction.get(source_key))

    submission_audit_fields = (
        "committee_review",
        "task_signature",
        "refresh_mode",
        "submission_lane",
        "direct_trade_candidate",
        "live_review_ready",
        "paper_lane_ready",
        "paper_account_id",
        "paper_account_status",
        "runtime_control_mode",
        "runtime_control_status",
        "promotion_review_id",
        "promotion_review_status",
        "promotion_review_recommendation",
        "pool_admission_applied",
        "promotion_applied_transition",
        "formal_track_requested",
        "formal_track_eligible",
        "formal_track_blockers",
        "submission_action",
        "submission_action_type",
        "submission_action_trigger",
        "submission_action_gaps",
        "submission_action_fallback_conditions",
        "submission_action_next_step",
        "submission_action_completed",
        "task_preference",
        "candidate_provenance",
    )
    submission_audit = {}
    for field_name in submission_audit_fields:
        value = raw.get(field_name)
        if value in (None, "", [], {}):
            value = summary.get(field_name)
        if value not in (None, "", [], {}):
            submission_audit[field_name] = deepcopy(value)

    raw_strategy = raw.get("strategy")
    strategy_payload = dict(raw_strategy) if isinstance(raw_strategy, dict) else {}

    normalized = _shared_build_quality_report(
        strategy_id=str(strategy_id or summary.get("strategy_id") or raw.get("strategy_id") or "").strip(),
        strategy_type=(
            strategy_type
            or summary.get("strategy_type")
            or raw.get("strategy_type")
            or strategy_payload.get("strategy_type")
        ),
        quality_gate=quality_gate,
        validation_report=dict(raw.get("validation_report") or {}),
        risk_report=dict(raw.get("risk_report") or {}),
        dedup_report=dict(raw.get("dedup_report") or {}),
        backtest_metrics=backtest_metrics,
        snapshot=dict(raw.get("snapshot") or {}),
        status_after_review=summary.get("status_after_review") or raw.get("status_after_review"),
        review_source=summary.get("review_source") or default_review_source,
        report_type=str(raw.get("report_type") or "submission"),
        spawn_reason=summary.get("spawn_reason"),
        submission_audit=submission_audit or None,
    )
    normalized_summary = dict(normalized.get("summary") or {})
    for field_name in (
        "prediction_trace_id",
        "trace_id",
        "research_protocol_version",
        "candidate_contract_version",
        "spec_completeness",
        "field_provenance_summary",
        "completion_issues",
        "hard_failures",
        "gate_a",
        "gate_b",
        "gate_c",
    ):
        value = raw.get(field_name)
        if value in (None, "", [], {}):
            value = summary.get(field_name)
        if value in (None, "", [], {}):
            continue
        normalized[field_name] = deepcopy(value)
        normalized_summary[field_name] = deepcopy(value)
    normalized["summary"] = normalized_summary
    return {**raw, **normalized}


async def refresh_factory_run_detail_quality_contract(db, row: Optional[dict]) -> dict:
    detail = normalize_factory_run_detail_contract(row)
    if not detail or not db:
        return detail
    submission_artifact = dict(detail.get("submission_artifact") or {})
    strategy_briefs = [
        dict(item or {})
        for item in list(submission_artifact.get("strategy_briefs") or [])
        if isinstance(item, dict)
    ]
    if not strategy_briefs:
        return detail

    refreshed_briefs: list[dict[str, Any]] = []
    refreshed = False
    for brief in strategy_briefs:
        strategy_id = str(brief.get("strategy_id") or "").strip()
        if not strategy_id:
            refreshed_briefs.append(brief)
            continue
        latest_report = await get_latest_quality_report(db, strategy_id)
        if not latest_report:
            refreshed_briefs.append(brief)
            continue
        normalized_report = normalize_quality_report_contract(
            latest_report,
            strategy_id=strategy_id,
            strategy_type=brief.get("candidate_family") or brief.get("strategy_type"),
        )
        latest_summary = dict(normalized_report.get("summary") or {})
        raw_latest_summary = dict(latest_report.get("summary") or {})
        latest_quality_gate = dict(latest_report.get("quality_gate") or {})
        latest_validation_profile = dict(latest_report.get("validation_profile") or {})
        merged_brief = dict(brief)
        for key, value in raw_latest_summary.items():
            if value in (None, "", [], {}):
                continue
            latest_summary[key] = deepcopy(value)
        if latest_validation_profile.get("validation_focus") not in (None, "", [], {}):
            latest_summary["validation_focus"] = deepcopy(latest_validation_profile.get("validation_focus"))
        for metric_key in (
            "trade_density",
            "post_cost_sharpe",
            "deflated_sharpe_ratio",
            "pbo",
            "strict_incubation_ready",
            "live_candidate_ready",
        ):
            if latest_quality_gate.get(metric_key) not in (None, "", [], {}):
                latest_summary[metric_key] = deepcopy(latest_quality_gate.get(metric_key))
        for key, value in latest_summary.items():
            if value in (None, "", [], {}):
                continue
            merged_brief[key] = deepcopy(value)
        refreshed_briefs.append(merged_brief)
        refreshed = True

    if not refreshed:
        return detail

    refreshed_summary = _summarize_factory_submission_briefs(refreshed_briefs)
    submission_artifact["strategy_briefs"] = refreshed_briefs
    for key, value in refreshed_summary.items():
        submission_artifact[key] = deepcopy(value)

    detail["submission_artifact"] = submission_artifact
    for key, value in refreshed_summary.items():
        detail[key] = deepcopy(value)

    summary = dict(detail.get("summary") or {})
    for key, value in refreshed_summary.items():
        summary[key] = deepcopy(value)
    detail["summary"] = summary
    return detail


async def refresh_factory_run_summary_quality_contract(db, row: Optional[dict]) -> dict:
    detail = await refresh_factory_run_detail_quality_contract(db, row)
    if not detail:
        return {}
    summary = normalize_factory_run_summary_contract(detail)
    submission_artifact = dict(detail.get("submission_artifact") or summary.get("submission_artifact") or {})
    summary["submission_artifact"] = submission_artifact
    for field in _FACTORY_SUMMARY_OBSERVABILITY_FIELDS:
        value = detail.get(field)
        if value in (None, "", [], {}):
            continue
        summary[field] = deepcopy(value)
    summary["summary"] = merge_factory_run_summary_observability(
        summary.get("summary") or {},
        detail,
    )
    return summary


# list_quality_reports, get_latest_quality_report imported from strategy_lifecycle_shared


# ── Incubation overview builder (imported from strategy_lifecycle_shared) ────


# ── Backward-compatible aliases (underscore-prefixed names) ──────────────────
# The MCP adapter re-exports these names for existing integrations.
# The main strategy_manager.py re-exports them, but we also define them here so that
# the helpers module itself is self-contained for direct imports.

_compute_nav_series = compute_nav_series
_normalize_status_alias = normalize_status_alias
_validate_transition = validate_transition
_update_status = update_status
_save_quality_report = save_quality_report
_metric_bucket_value = metric_bucket_value
_normalize_time_filter = normalize_time_filter
_parse_bool = parse_bool
_quality_gate_reason_code = quality_gate_reason_code
_normalize_quality_gate_result = normalize_quality_gate_result
_is_factory_ai_prototype_strategy = is_factory_ai_prototype_strategy
_has_only_statistical_gate_failures = has_only_statistical_gate_failures
_safe_metric_value = safe_metric_value
_maybe_grant_provisional_incubation = maybe_grant_provisional_incubation
_build_quality_report = build_quality_report
_list_quality_reports = list_quality_reports
_get_latest_quality_report = get_latest_quality_report
_build_incubation_overview = build_incubation_overview
