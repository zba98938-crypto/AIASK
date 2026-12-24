"""Evidence coverage, candidate families and generation lanes for the factory reports."""
from __future__ import annotations

from typing import Any

from .confidence import evaluate_confidence_contract
from .state_machine import normalize_status_alias
from .report_metrics import (
    _grade_rates,
    _is_raw_b_or_above,
    _normalized_text,
    _percentile,
    _rate,
    _safe_float,
)


_FACTORY_GENERATION_LANE_SORT_ORDER = {
    "l0_local_rule": 0,
    "l1_historical_guided": 1,
    "l2_external_known_type": 2,
    "l2_hypothesis_lowering": 3,
    "l3_open_dsl": 4,
    "unknown": 99,
}


def _brief_holding_bucket(payload: dict[str, Any]) -> str:
    return str(
        payload.get("holding_period_bucket")
        or payload.get("holding_bucket")
        or "unknown"
    ).strip().lower() or "unknown"


def _brief_target_universe_key(payload: dict[str, Any]) -> str:
    target_pool_id = str(payload.get("target_pool_id") or "").strip()
    if target_pool_id:
        return target_pool_id
    task_signature = str(payload.get("task_signature") or "").strip()
    if task_signature:
        return task_signature
    validation_focus = str(
        payload.get("validation_focus")
        or dict(payload.get("validation_profile") or {}).get("validation_focus")
        or ""
    ).strip()
    if validation_focus:
        return f"focus:{validation_focus}"
    return "unknown"


def _high_confidence_text(payload: dict[str, Any], key: str) -> str | None:
    record = dict(payload or {})
    params = dict(record.get("params") or {})
    incubation_overview = dict(record.get("incubation_overview") or {})
    for value in (
        record.get(key),
        incubation_overview.get(key),
        params.get(key),
    ):
        token = str(value or "").strip().lower()
        if token:
            return token
    return None


def _high_confidence_mapping(payload: dict[str, Any], key: str) -> dict[str, Any]:
    record = dict(payload or {})
    params = dict(record.get("params") or {})
    incubation_overview = dict(record.get("incubation_overview") or {})
    for value in (
        record.get(key),
        incubation_overview.get(key),
        params.get(key),
    ):
        if isinstance(value, dict):
            return dict(value)
    return {}


def _resolve_confidence_contract_status(payload: dict[str, Any]) -> str | None:
    explicit = _high_confidence_text(payload, "confidence_contract_status")
    contract = _high_confidence_mapping(payload, "confidence_contract")
    if contract:
        status, _ = evaluate_confidence_contract(contract)
        return status
    if explicit:
        return explicit
    if not contract:
        return None
    return None


def _resolve_evidence_alignment_status(payload: dict[str, Any]) -> str | None:
    record = dict(payload or {})
    params = dict(record.get("params") or {})
    audit = dict(
        record.get("evidence_alignment_audit")
        or params.get("evidence_alignment_audit")
        or {}
    )
    status = str(
        audit.get("evidence_alignment_status") or record.get("evidence_alignment_status") or ""
    ).strip().lower()
    if status:
        return status
    if record.get("legacy_semantic_contract") is True or params.get("legacy_semantic_contract") is True:
        return "legacy"
    return None


def _summarize_high_confidence_quality(records: list[dict[str, Any]]) -> dict[str, Any]:
    prediction_quality_distribution: dict[str, int] = {}
    execution_quality_distribution: dict[str, int] = {}
    evidence_alignment_distribution: dict[str, int] = {}
    confidence_contract_ready_count = 0
    total = len(records)
    for record in list(records or []):
        payload = dict(record or {})
        prediction_label = _high_confidence_text(payload, "prediction_quality_label")
        execution_label = _high_confidence_text(payload, "execution_quality_label")
        evidence_alignment_status = _resolve_evidence_alignment_status(payload)
        confidence_contract_status = _resolve_confidence_contract_status(payload)
        if prediction_label:
            prediction_quality_distribution[prediction_label] = (
                prediction_quality_distribution.get(prediction_label, 0) + 1
            )
        if execution_label:
            execution_quality_distribution[execution_label] = (
                execution_quality_distribution.get(execution_label, 0) + 1
            )
        if evidence_alignment_status:
            evidence_alignment_distribution[evidence_alignment_status] = (
                evidence_alignment_distribution.get(evidence_alignment_status, 0) + 1
            )
        if confidence_contract_status in {"diagnostic_ready", "comparable_ready"}:
            confidence_contract_ready_count += 1
    return {
        "prediction_quality_distribution": prediction_quality_distribution,
        "execution_quality_distribution": execution_quality_distribution,
        "evidence_alignment_distribution": evidence_alignment_distribution,
        "confidence_contract_ready_rate": (
            round(confidence_contract_ready_count / total, 4) if total else 0.0
        ),
    }


def _build_family_quality_panel(overviews: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    for overview in list(overviews or []):
        payload = dict(overview or {})
        family = str(payload.get("candidate_family") or payload.get("strategy_type") or "unknown").strip().lower() or "unknown"
        holding_bucket = str(payload.get("holding_period_bucket") or "unknown").strip().lower() or "unknown"
        validation_focus = str(payload.get("validation_focus") or "unknown").strip().lower() or "unknown"
        key = (family, holding_bucket, validation_focus)
        bucket = buckets.setdefault(
            key,
            {
                "strategy_family": family,
                "holding_period_bucket": holding_bucket,
                "validation_focus": validation_focus,
                "strategy_count": 0,
                "raw_validation_grade_distribution": {},
                "effective_validation_grade_distribution": {},
                "raw_validation_total_scores": [],
                "strict_incubation_ready_count": 0,
                "live_candidate_ready_count": 0,
                "raw_b_or_above_count": 0,
                "strict_ready_given_raw_b_count": 0,
                "live_ready_given_raw_b_count": 0,
                "trade_density_values": [],
                "post_cost_sharpe_values": [],
                "deflated_sharpe_ratio_values": [],
                "pbo_values": [],
            },
        )
        bucket["strategy_count"] += 1
        raw_grade = str(payload.get("raw_validation_grade") or payload.get("validation_grade") or "").strip().upper()
        effective_grade = str(
            payload.get("effective_validation_grade") or payload.get("validation_grade") or ""
        ).strip().upper()
        if raw_grade:
            bucket["raw_validation_grade_distribution"][raw_grade] = (
                bucket["raw_validation_grade_distribution"].get(raw_grade, 0) + 1
            )
        if effective_grade:
            bucket["effective_validation_grade_distribution"][effective_grade] = (
                bucket["effective_validation_grade_distribution"].get(effective_grade, 0) + 1
            )
        if payload.get("raw_validation_total_score") is not None:
            bucket["raw_validation_total_scores"].append(_safe_float(payload.get("raw_validation_total_score")))
        strict_ready = payload.get("strict_incubation_ready") is True
        live_ready = payload.get("live_candidate_ready") is True
        if strict_ready:
            bucket["strict_incubation_ready_count"] += 1
        if live_ready:
            bucket["live_candidate_ready_count"] += 1
        if _is_raw_b_or_above(raw_grade):
            bucket["raw_b_or_above_count"] += 1
            if strict_ready:
                bucket["strict_ready_given_raw_b_count"] += 1
            if live_ready:
                bucket["live_ready_given_raw_b_count"] += 1
        for metric_key, bucket_key in (
            ("trade_density", "trade_density_values"),
            ("post_cost_sharpe", "post_cost_sharpe_values"),
            ("deflated_sharpe_ratio", "deflated_sharpe_ratio_values"),
            ("pbo", "pbo_values"),
        ):
            if payload.get(metric_key) is not None:
                bucket[bucket_key].append(_safe_float(payload.get(metric_key)))

    panel: list[dict[str, Any]] = []
    for bucket in buckets.values():
        strategy_count = int(bucket.get("strategy_count") or 0)
        raw_distribution = dict(bucket.get("raw_validation_grade_distribution") or {})
        raw_scores = list(bucket.get("raw_validation_total_scores") or [])
        trade_density_values = list(bucket.get("trade_density_values") or [])
        post_cost_sharpe_values = list(bucket.get("post_cost_sharpe_values") or [])
        dsr_values = list(bucket.get("deflated_sharpe_ratio_values") or [])
        pbo_values = list(bucket.get("pbo_values") or [])
        raw_b_or_above_count = int(bucket.get("raw_b_or_above_count") or 0)
        strict_ready_given_raw_b_count = int(
            bucket.get("strict_ready_given_raw_b_count") or 0
        )
        live_ready_given_raw_b_count = int(bucket.get("live_ready_given_raw_b_count") or 0)
        item = {
            "strategy_family": bucket.get("strategy_family"),
            "holding_period_bucket": bucket.get("holding_period_bucket"),
            "validation_focus": bucket.get("validation_focus"),
            "strategy_count": strategy_count,
            "raw_validation_grade_distribution": raw_distribution,
            "effective_validation_grade_distribution": dict(
                bucket.get("effective_validation_grade_distribution") or {}
            ),
            "raw_validation_total_score_mean": round(sum(raw_scores) / len(raw_scores), 4) if raw_scores else 0.0,
            "strict_incubation_ready_count": int(bucket.get("strict_incubation_ready_count") or 0),
            "strict_incubation_ready_rate": round(
                int(bucket.get("strict_incubation_ready_count") or 0) / strategy_count,
                4,
            ) if strategy_count else 0.0,
            "live_candidate_ready_count": int(bucket.get("live_candidate_ready_count") or 0),
            "live_candidate_ready_rate": round(
                int(bucket.get("live_candidate_ready_count") or 0) / strategy_count,
                4,
            ) if strategy_count else 0.0,
            "raw_b_or_above_count": raw_b_or_above_count,
            "raw_b_or_above_rate": _rate(raw_b_or_above_count, strategy_count),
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
            "mean_trade_density": round(sum(trade_density_values) / len(trade_density_values), 4)
            if trade_density_values else 0.0,
            "mean_post_cost_sharpe": round(sum(post_cost_sharpe_values) / len(post_cost_sharpe_values), 4)
            if post_cost_sharpe_values else 0.0,
            "mean_deflated_sharpe_ratio": round(sum(dsr_values) / len(dsr_values), 4)
            if dsr_values else 0.0,
            "mean_pbo": round(sum(pbo_values) / len(pbo_values), 4) if pbo_values else 0.0,
        }
        item.update(_grade_rates(raw_distribution, strategy_count))
        item.update(
            {
                "family_raw_a_rate": item.get("raw_validation_a_rate", 0.0),
                "family_raw_b_rate": item.get("raw_validation_b_rate", 0.0),
                "family_raw_c_rate": item.get("raw_validation_c_rate", 0.0),
                "family_raw_d_rate": item.get("raw_validation_d_rate", 0.0),
                "family_strict_incubation_ready_rate": item.get(
                    "strict_incubation_ready_rate",
                    0.0,
                ),
                "family_live_candidate_ready_rate": item.get(
                    "live_candidate_ready_rate",
                    0.0,
                ),
                "family_mean_trade_density": item.get("mean_trade_density", 0.0),
                "family_mean_post_cost_sharpe": item.get("mean_post_cost_sharpe", 0.0),
                "family_mean_dsr": item.get("mean_deflated_sharpe_ratio", 0.0),
                "family_mean_pbo": item.get("mean_pbo", 0.0),
            }
        )
        panel.append(item)
    panel.sort(
        key=lambda item: (
            int(item.get("strategy_count") or 0),
            float(item.get("raw_validation_b_rate") or 0.0),
            float(item.get("raw_validation_a_rate") or 0.0),
            str(item.get("strategy_family") or ""),
        ),
        reverse=True,
    )
    return panel[:24]


def _extract_generation_lane(payload: dict[str, Any]) -> dict[str, str]:
    data = dict(payload or {})
    params = dict(data.get("params") or {})
    candidate_provenance = dict(
        data.get("candidate_provenance")
        or params.get("candidate_provenance")
        or {}
    )
    quota_fill = dict(data.get("quota_fill") or params.get("quota_fill") or {})
    tags = {
        _normalized_text(tag)
        for tag in [*list(data.get("tags") or []), *list(params.get("tags") or [])]
        if _normalized_text(tag)
    }

    generator_mode = (
        _normalized_text(data.get("generator_mode"))
        or _normalized_text(data.get("generator_type"))
        or _normalized_text(params.get("generator_mode"))
        or _normalized_text(params.get("generator_type"))
        or _normalized_text(candidate_provenance.get("generator_mode"))
        or _normalized_text(candidate_provenance.get("generator_type"))
    )
    candidate_lane = (
        _normalized_text(data.get("candidate_lane"))
        or _normalized_text(params.get("candidate_lane"))
        or _normalized_text(candidate_provenance.get("candidate_lane"))
    )
    parameter_source = (
        _normalized_text(data.get("parameter_source"))
        or _normalized_text(params.get("parameter_source"))
        or _normalized_text(quota_fill.get("parameter_source"))
    )
    fill_source_mode = (
        _normalized_text(data.get("fill_source_mode"))
        or _normalized_text(params.get("fill_source_mode"))
        or _normalized_text(quota_fill.get("fill_source_mode"))
    )

    if (
        candidate_lane == "l3_open_dsl"
        or generator_mode in {"llm_defined", "open_dsl", "llm_defined_dsl"}
        or "llm_defined" in tags
        or "open_dsl" in tags
    ):
        return {
            "lane_key": "l3_open_dsl",
            "lane_label": "L3 Open DSL",
            "generation_tier": "L3",
            "generator_mode": generator_mode or "llm_defined",
        }
    if (
        candidate_lane == "l2_hypothesis_lowering"
        or generator_mode in {"llm_hypothesis_compiler", "hypothesis_replay"}
    ):
        return {
            "lane_key": "l2_hypothesis_lowering",
            "lane_label": "L2 Hypothesis Lowering",
            "generation_tier": "L2",
            "generator_mode": generator_mode or "llm_hypothesis_compiler",
        }
    if parameter_source == "historical_distribution" or fill_source_mode == "historical_guided":
        return {
            "lane_key": "l1_historical_guided",
            "lane_label": "L1 Historical Guided Rule",
            "generation_tier": "L1",
            "generator_mode": generator_mode or "rule",
        }
    if (
        generator_mode in {
            "external_llm",
            "pipeline_staged",
            "llm_proxy",
            "llm_proxy_fallback",
            "external_llm_open_dsl",
            "rl_bandit",
        }
        or "external_llm" in tags
        or "ai_generated" in tags
    ):
        return {
            "lane_key": "l2_external_known_type",
            "lane_label": "L2 External Known-Type",
            "generation_tier": "L2",
            "generator_mode": generator_mode or "external_llm",
        }
    if (
        generator_mode in {"bulk_stock_matrix", "rule", "local_rule", "local_rule_v1"}
        or "rule" in tags
        or data.get("generation_reason")
        or data.get("spawn_reason")
    ):
        return {
            "lane_key": "l0_local_rule",
            "lane_label": "L0 Local Rule",
            "generation_tier": "L0",
            "generator_mode": generator_mode or "rule",
        }
    return {
        "lane_key": "unknown",
        "lane_label": "Unknown / Unlabeled",
        "generation_tier": "unknown",
        "generator_mode": generator_mode or "unknown",
    }


def _build_generation_lane_quality_panel(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    buckets: dict[str, dict[str, Any]] = {}
    generator_mode_counts: dict[str, int] = {}
    for record in list(records or []):
        payload = dict(record or {})
        lane = _extract_generation_lane(payload)
        lane_key = lane["lane_key"]
        generator_mode = lane["generator_mode"]
        generator_mode_counts[generator_mode] = generator_mode_counts.get(generator_mode, 0) + 1
        bucket = buckets.setdefault(
            lane_key,
            {
                "lane_key": lane_key,
                "lane_label": lane["lane_label"],
                "generation_tier": lane["generation_tier"],
                "strategy_count": 0,
                "status_counts": {},
                "generator_mode_counts": {},
                "strategy_family_counts": {},
                "raw_validation_grade_distribution": {},
                "effective_validation_grade_distribution": {},
                "raw_validation_total_scores": [],
                "strict_incubation_ready_count": 0,
                "live_candidate_ready_count": 0,
                "promotion_ready_count": 0,
                "quality_passed_count": 0,
                "raw_b_or_above_count": 0,
                "strict_ready_given_raw_b_count": 0,
                "live_ready_given_raw_b_count": 0,
            },
        )
        bucket["strategy_count"] += 1
        bucket["generator_mode_counts"][generator_mode] = (
            bucket["generator_mode_counts"].get(generator_mode, 0) + 1
        )

        status_key = normalize_status_alias(payload.get("status"))
        if status_key:
            bucket["status_counts"][status_key] = bucket["status_counts"].get(status_key, 0) + 1

        family = str(
            payload.get("candidate_family")
            or payload.get("strategy_type")
            or "unknown"
        ).strip().lower() or "unknown"
        bucket["strategy_family_counts"][family] = (
            bucket["strategy_family_counts"].get(family, 0) + 1
        )

        raw_grade = str(
            payload.get("raw_validation_grade")
            or payload.get("validation_grade")
            or ""
        ).strip().upper()
        effective_grade = str(
            payload.get("effective_validation_grade")
            or payload.get("validation_grade")
            or ""
        ).strip().upper()
        if raw_grade:
            bucket["raw_validation_grade_distribution"][raw_grade] = (
                bucket["raw_validation_grade_distribution"].get(raw_grade, 0) + 1
            )
        if effective_grade:
            bucket["effective_validation_grade_distribution"][effective_grade] = (
                bucket["effective_validation_grade_distribution"].get(effective_grade, 0) + 1
            )
        if payload.get("raw_validation_total_score") is not None:
            bucket["raw_validation_total_scores"].append(
                _safe_float(payload.get("raw_validation_total_score"))
            )

        strict_ready = payload.get("strict_incubation_ready") is True
        live_ready = payload.get("live_candidate_ready") is True
        if strict_ready:
            bucket["strict_incubation_ready_count"] += 1
        if live_ready:
            bucket["live_candidate_ready_count"] += 1
        if payload.get("promotion_ready"):
            bucket["promotion_ready_count"] += 1
        if payload.get("quality_passed"):
            bucket["quality_passed_count"] += 1
        if _is_raw_b_or_above(raw_grade):
            bucket["raw_b_or_above_count"] += 1
            if strict_ready:
                bucket["strict_ready_given_raw_b_count"] += 1
            if live_ready:
                bucket["live_ready_given_raw_b_count"] += 1

    panel: list[dict[str, Any]] = []
    for bucket in buckets.values():
        strategy_count = int(bucket.get("strategy_count") or 0)
        raw_distribution = dict(bucket.get("raw_validation_grade_distribution") or {})
        raw_scores = list(bucket.get("raw_validation_total_scores") or [])
        raw_b_or_above_count = int(bucket.get("raw_b_or_above_count") or 0)
        panel.append(
            {
                "lane_key": bucket.get("lane_key"),
                "lane_label": bucket.get("lane_label"),
                "generation_tier": bucket.get("generation_tier"),
                "strategy_count": strategy_count,
                "status_counts": dict(bucket.get("status_counts") or {}),
                "generator_mode_counts": dict(bucket.get("generator_mode_counts") or {}),
                "strategy_family_counts": dict(bucket.get("strategy_family_counts") or {}),
                "raw_validation_grade_distribution": raw_distribution,
                "effective_validation_grade_distribution": dict(
                    bucket.get("effective_validation_grade_distribution") or {}
                ),
                "raw_validation_total_score_mean": round(
                    sum(raw_scores) / len(raw_scores),
                    4,
                ) if raw_scores else 0.0,
                **_grade_rates(raw_distribution, strategy_count),
                "strict_incubation_ready_count": int(
                    bucket.get("strict_incubation_ready_count") or 0
                ),
                "strict_incubation_ready_rate": _rate(
                    int(bucket.get("strict_incubation_ready_count") or 0),
                    strategy_count,
                ),
                "live_candidate_ready_count": int(
                    bucket.get("live_candidate_ready_count") or 0
                ),
                "live_candidate_ready_rate": _rate(
                    int(bucket.get("live_candidate_ready_count") or 0),
                    strategy_count,
                ),
                "promotion_ready_count": int(bucket.get("promotion_ready_count") or 0),
                "promotion_ready_rate": _rate(
                    int(bucket.get("promotion_ready_count") or 0),
                    strategy_count,
                ),
                "quality_passed_count": int(bucket.get("quality_passed_count") or 0),
                "quality_pass_rate": _rate(
                    int(bucket.get("quality_passed_count") or 0),
                    strategy_count,
                ),
                "raw_b_or_above_count": raw_b_or_above_count,
                "raw_b_or_above_rate": _rate(raw_b_or_above_count, strategy_count),
                "strict_ready_given_raw_b_count": int(
                    bucket.get("strict_ready_given_raw_b_count") or 0
                ),
                "strict_ready_given_raw_b_rate": _rate(
                    int(bucket.get("strict_ready_given_raw_b_count") or 0),
                    raw_b_or_above_count,
                ),
                "live_ready_given_raw_b_count": int(
                    bucket.get("live_ready_given_raw_b_count") or 0
                ),
                "live_ready_given_raw_b_rate": _rate(
                    int(bucket.get("live_ready_given_raw_b_count") or 0),
                    raw_b_or_above_count,
                ),
            }
        )
    panel.sort(
        key=lambda item: (
            _FACTORY_GENERATION_LANE_SORT_ORDER.get(
                str(item.get("lane_key") or ""),
                _FACTORY_GENERATION_LANE_SORT_ORDER["unknown"],
            ),
            -int(item.get("strategy_count") or 0),
            str(item.get("lane_label") or ""),
        )
    )
    return panel, generator_mode_counts



def _summarize_factory_submission_briefs(strategy_briefs: list[dict[str, Any]]) -> dict[str, Any]:
    briefs = [dict(item or {}) for item in list(strategy_briefs or []) if isinstance(item, dict)]
    strategy_count = len(briefs)
    validation_grade_distribution: dict[str, int] = {}
    raw_validation_grade_distribution: dict[str, int] = {}
    effective_validation_grade_distribution: dict[str, int] = {}
    raw_validation_total_scores: list[float] = []
    strict_incubation_ready_count = 0
    live_candidate_ready_count = 0
    raw_b_or_above_count = 0
    strict_ready_given_raw_b_count = 0
    live_ready_given_raw_b_count = 0
    strict_live_alignment_gap_count = 0
    strict_live_alignment_status_counts: dict[str, int] = {}
    candidate_local_attempt_count = 0
    task_local_attempt_count = 0
    cohort_effective_trials = 0.0
    economic_semantics_missing_count = 0
    unique_family_holding_universe: set[tuple[str, str, str]] = set()
    for brief in briefs:
        validation_grade = str(brief.get("validation_grade") or "").strip().upper()
        raw_validation_grade = str(
            brief.get("raw_validation_grade") or validation_grade or ""
        ).strip().upper()
        effective_validation_grade = str(
            brief.get("effective_validation_grade") or validation_grade or ""
        ).strip().upper()
        strict_ready = brief.get("strict_incubation_ready") is True
        live_ready = brief.get("live_candidate_ready") is True
        if strict_ready and live_ready:
            alignment_status = "aligned_live_ready"
        elif strict_ready:
            alignment_status = "strict_only_gap"
        elif live_ready:
            alignment_status = "live_ready_without_strict"
        else:
            alignment_status = "aligned_blocked"
        strict_live_alignment_status_counts[alignment_status] = (
            strict_live_alignment_status_counts.get(alignment_status, 0) + 1
        )
        if validation_grade:
            validation_grade_distribution[validation_grade] = (
                validation_grade_distribution.get(validation_grade, 0) + 1
            )
        if raw_validation_grade:
            raw_validation_grade_distribution[raw_validation_grade] = (
                raw_validation_grade_distribution.get(raw_validation_grade, 0) + 1
            )
        if effective_validation_grade:
            effective_validation_grade_distribution[effective_validation_grade] = (
                effective_validation_grade_distribution.get(effective_validation_grade, 0) + 1
            )
        if brief.get("raw_validation_total_score") is not None:
            raw_validation_total_scores.append(_safe_float(brief.get("raw_validation_total_score")))
        if strict_ready:
            strict_incubation_ready_count += 1
        if live_ready:
            live_candidate_ready_count += 1
        if strict_ready and not live_ready:
            strict_live_alignment_gap_count += 1
        if _is_raw_b_or_above(raw_validation_grade):
            raw_b_or_above_count += 1
            if strict_ready:
                strict_ready_given_raw_b_count += 1
            if live_ready:
                live_ready_given_raw_b_count += 1
        candidate_local_attempt_count += int(brief.get("candidate_local_attempt_count") or 0)
        task_local_attempt_count += int(brief.get("task_local_attempt_count") or 0)
        cohort_effective_trials += _safe_float(brief.get("cohort_effective_trials"), 0.0)
        if brief.get("economic_semantics_missing") is True:
            economic_semantics_missing_count += 1
        unique_family_holding_universe.add(
            (
                str(brief.get("candidate_family") or brief.get("strategy_type") or "unknown").strip().lower() or "unknown",
                _brief_holding_bucket(brief),
                _brief_target_universe_key(brief),
            )
        )

    summary = {
        "strategy_count": strategy_count,
        "validation_grade_distribution": validation_grade_distribution,
        "raw_validation_grade_distribution": raw_validation_grade_distribution,
        "effective_validation_grade_distribution": effective_validation_grade_distribution,
        "raw_validation_total_score_mean": round(
            sum(raw_validation_total_scores) / len(raw_validation_total_scores),
            4,
        ) if raw_validation_total_scores else 0.0,
        "raw_validation_total_score_p50": _percentile(raw_validation_total_scores, 0.5),
        "raw_validation_total_score_p90": _percentile(raw_validation_total_scores, 0.9),
        "strict_incubation_ready_count": strict_incubation_ready_count,
        "strict_incubation_ready_rate": _rate(strict_incubation_ready_count, strategy_count),
        "live_candidate_ready_count": live_candidate_ready_count,
        "live_candidate_ready_rate": _rate(live_candidate_ready_count, strategy_count),
        "raw_b_or_above_count": raw_b_or_above_count,
        "raw_b_or_above_rate": _rate(raw_b_or_above_count, strategy_count),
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
        "strict_live_alignment_gap_rate": _rate(
            strict_live_alignment_gap_count,
            strategy_count,
        ),
        "strict_live_alignment_status_counts": strict_live_alignment_status_counts,
        "validation_family_quality_panel": _build_family_quality_panel(briefs),
        "candidate_local_attempt_count": candidate_local_attempt_count,
        "task_local_attempt_count": task_local_attempt_count,
        "cohort_effective_trials": round(cohort_effective_trials, 4),
        "unique_family_holding_universe_count": len(unique_family_holding_universe),
        "economic_semantics_missing_count": economic_semantics_missing_count,
    }
    summary.update(_grade_rates(raw_validation_grade_distribution, strategy_count))
    summary.update(_summarize_high_confidence_quality(briefs))
    return summary
