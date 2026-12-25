"""验证等级、统计口径与分族质量面板。"""
from __future__ import annotations

import logging
from typing import Any

from .fields import _compact_list, _compact_mapping, _normalized_text, _safe_int, _string

logger = logging.getLogger(__name__)


def _family_outcome_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    family_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    lane_counts: dict[str, int] = {}
    for item in list(items or []):
        family = _candidate_family(item)
        if family:
            family_counts[family] = family_counts.get(family, 0) + 1
        status = _normalized_text(item.get("status") or item.get("final_status"))
        if status:
            status_counts[status] = status_counts.get(status, 0) + 1
        lane = _normalized_text(item.get("submission_lane"))
        if lane:
            lane_counts[lane] = lane_counts.get(lane, 0) + 1
    return {
        "family_counts": family_counts,
        "status_counts": status_counts,
        "submission_lane_counts": lane_counts,
    }


def _top_counts(counts: dict[str, int], *, label_key: str = "name", limit: int = 5) -> list[dict[str, Any]]:
    items = [
        {label_key: _string(name), "count": _safe_int(count)}
        for name, count in dict(counts or {}).items()
        if _string(name) and _safe_int(count) > 0
    ]
    items.sort(key=lambda item: (-_safe_int(item.get("count")), _string(item.get(label_key))))
    return items[: max(1, int(limit or 5))]


def _count_by(items: list[dict[str, Any]], resolver) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in list(items or []):
        key = _normalized_text(resolver(dict(item or {})))
        if not key:
            continue
        counts[key] = counts.get(key, 0) + 1
    return counts


def _compact_reason_topn(items: Any, *, limit: int = 5) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in list(items or [])[:limit]:
        payload = dict(item or {})
        reason = _string(payload.get("reason_code") or payload.get("reason"))
        if not reason:
            continue
        result.append(
            {
                "reason": reason,
                "count": _safe_int(payload.get("count"), 0),
            }
        )
    return result


def _has_mapping(item: dict[str, Any], key: str) -> bool:
    return bool(_compact_mapping(dict(item or {}).get(key)))


def _has_text(item: dict[str, Any], key: str) -> bool:
    return bool(_string(dict(item or {}).get(key)))


def _primary_validation_layer(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    validation_profile = dict(payload.get("validation_profile") or {})
    return _string(payload.get("primary_validation_layer") or validation_profile.get("primary_validation_layer"))


def _validation_profile_name(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    validation_profile = dict(payload.get("validation_profile") or {})
    return _string(validation_profile.get("profile"))


def _constraint_violation(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    constraint_check = dict(payload.get("constraint_check") or {})
    return _string(constraint_check.get("constraint_violation"))


def _committee_decision(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    committee_review = dict(payload.get("committee_review") or {})
    return _string(committee_review.get("decision"))


def _candidate_family(item: dict[str, Any]) -> str:
    """Count recorded families as submitted, preserving case and top-level precedence."""
    payload = dict(item or {})
    candidate_provenance = dict(payload.get("candidate_provenance") or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    return _string(
        payload.get("candidate_family")
        or candidate_provenance.get("candidate_family")
        or quality_summary.get("candidate_family")
        or payload.get("strategy_type")
    )


def _holding_bucket(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    candidate_provenance = dict(payload.get("candidate_provenance") or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    return _string(
        payload.get("holding_period_bucket")
        or candidate_provenance.get("holding_period_bucket")
        or quality_summary.get("holding_period_bucket")
    )


def _target_universe_key(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    contract_snapshot = dict(payload.get("candidate_contract_snapshot") or {})
    targeting = dict(contract_snapshot.get("targeting") or {})
    target_pool_id = _string(payload.get("target_pool_id") or targeting.get("target_pool_id"))
    if target_pool_id:
        return target_pool_id
    target_symbols = _compact_list(
        payload.get("target_symbols") or targeting.get("target_symbols"),
        limit=12,
    )
    return ",".join(target_symbols)


def _validation_grade(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    gate = dict(payload.get("gate_3") or {})
    admission_review_context = dict(gate.get("admission_review_context") or {})
    incubation_review_context = dict(
        dict((gate.get("admission_evaluations") or {}).get("incubation") or {}).get("review_context") or {}
    )
    return (
        _string(
            payload.get("validation_grade")
            or quality_summary.get("validation_grade")
            or gate.get("validation_grade")
            or admission_review_context.get("validation_grade")
            or incubation_review_context.get("validation_grade")
        ).upper()
    )


def _raw_validation_grade(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    gate = dict(payload.get("gate_3") or {})
    admission_review_context = dict(gate.get("admission_review_context") or {})
    incubation_review_context = dict(
        dict((gate.get("admission_evaluations") or {}).get("incubation") or {}).get("review_context") or {}
    )
    return (
        _string(
            payload.get("raw_validation_grade")
            or quality_summary.get("raw_validation_grade")
            or gate.get("raw_validation_grade")
            or admission_review_context.get("validation_grade")
            or incubation_review_context.get("validation_grade")
            or payload.get("validation_grade")
            or quality_summary.get("validation_grade")
            or gate.get("validation_grade")
        ).upper()
    )


def _effective_validation_grade(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    gate = dict(payload.get("gate_3") or {})
    admission_review_context = dict(gate.get("admission_review_context") or {})
    incubation_review_context = dict(
        dict((gate.get("admission_evaluations") or {}).get("incubation") or {}).get("review_context") or {}
    )
    return (
        _string(
            payload.get("effective_validation_grade")
            or quality_summary.get("effective_validation_grade")
            or gate.get("effective_validation_grade")
            or payload.get("validation_grade")
            or quality_summary.get("validation_grade")
            or gate.get("validation_grade")
            or admission_review_context.get("validation_grade")
            or incubation_review_context.get("validation_grade")
        ).upper()
    )


def _validation_grade_adjustment_reason(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    gate = dict(payload.get("gate_3") or {})
    trade_quality_adjustment = dict(payload.get("trade_quality_adjustment") or {})
    admission_review_context = dict(gate.get("admission_review_context") or {})
    incubation_review_context = dict(
        dict((gate.get("admission_evaluations") or {}).get("incubation") or {}).get("review_context")
        or {}
    )
    return _string(
        payload.get("validation_grade_adjustment_reason")
        or quality_summary.get("validation_grade_adjustment_reason")
        or gate.get("validation_grade_adjustment_reason")
        or admission_review_context.get("validation_grade_adjustment_reason")
        or incubation_review_context.get("validation_grade_adjustment_reason")
        or trade_quality_adjustment.get("adjustment_reason")
    )


def _validation_focus(item: dict[str, Any]) -> str:
    payload = dict(item or {})
    validation_profile = dict(payload.get("validation_profile") or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    gate = dict(payload.get("gate_3") or {})
    return _string(
        payload.get("validation_focus")
        or validation_profile.get("validation_focus")
        or quality_summary.get("validation_focus")
        or gate.get("validation_focus")
    )


def _validation_total_score(item: dict[str, Any], *, raw: bool) -> float | None:
    payload = dict(item or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    gate = dict(payload.get("gate_3") or {})
    keys = (
        (
            "raw_validation_total_score",
            "validation_total_score",
            "raw_total_score",
            "total_score",
            "candidate_validation_score",
        )
        if raw
        else ("validation_total_score", "effective_validation_total_score", "total_score")
    )
    for source in (payload, quality_summary, gate):
        for key in keys:
            value = source.get(key)
            if value is None:
                continue
            try:
                return float(value)
            except Exception as _swallowed:
                logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                continue
    return None


def _bool_payload(item: dict[str, Any], *keys: str) -> bool:
    payload = dict(item or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    gate = dict(payload.get("gate_3") or {})
    for source in (payload, quality_summary, gate):
        for key in keys:
            if key in source and source.get(key) is not None:
                return bool(source.get(key))
    return False

def _metric_payload(item: dict[str, Any], *keys: str) -> float | None:
    payload = dict(item or {})
    quality_summary = dict(payload.get("quality_summary") or {})
    run_correction = dict(payload.get("run_correction") or {})
    gate = dict(payload.get("gate_3") or {})
    for source in (payload, quality_summary, run_correction, gate):
        for key in keys:
            value = source.get(key)
            if value is None:
                continue
            try:
                return float(value)
            except Exception as _swallowed:
                logger.warning("swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                continue
    return None


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(value) for value in values)
    if len(ordered) == 1:
        return round(ordered[0], 4)
    p = max(0.0, min(float(percentile), 1.0))
    index = p * (len(ordered) - 1)
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    weight = index - lower
    result = ordered[lower] * (1.0 - weight) + ordered[upper] * weight
    return round(result, 4)


def _grade_rates(distribution: dict[str, int], total: int) -> dict[str, float]:
    denominator = max(int(total or 0), 1)
    return {
        "raw_validation_a_rate": round(int(distribution.get("A") or 0) / denominator, 4) if total else 0.0,
        "raw_validation_b_rate": round(int(distribution.get("B") or 0) / denominator, 4) if total else 0.0,
        "raw_validation_c_rate": round(int(distribution.get("C") or 0) / denominator, 4) if total else 0.0,
        "raw_validation_d_rate": round(int(distribution.get("D") or 0) / denominator, 4) if total else 0.0,
    }


def _rate(count: int, total: int) -> float:
    return round(int(count or 0) / int(total or 0), 4) if total else 0.0


def _is_raw_b_or_above(grade: str) -> bool:
    return str(grade or "").strip().upper() in {"A", "B"}


def _aggregate_family_quality_panel(strategies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in list(strategies or []):
        family = _candidate_family(item) or "unknown"
        holding_bucket = _holding_bucket(item) or "unknown"
        validation_focus = _validation_focus(item) or "unknown"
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
        raw_grade = _raw_validation_grade(item)
        effective_grade = _effective_validation_grade(item)
        if raw_grade:
            bucket["raw_validation_grade_distribution"][raw_grade] = (
                bucket["raw_validation_grade_distribution"].get(raw_grade, 0) + 1
            )
        if effective_grade:
            bucket["effective_validation_grade_distribution"][effective_grade] = (
                bucket["effective_validation_grade_distribution"].get(effective_grade, 0) + 1
            )
        raw_score = _validation_total_score(item, raw=True)
        if raw_score is not None:
            bucket["raw_validation_total_scores"].append(float(raw_score))
        strict_ready = _bool_payload(item, "strict_incubation_ready")
        live_ready = _bool_payload(item, "live_candidate_ready")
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
        trade_density = _metric_payload(item, "trade_density")
        if trade_density is not None:
            bucket["trade_density_values"].append(float(trade_density))
        post_cost_sharpe = _metric_payload(item, "post_cost_sharpe")
        if post_cost_sharpe is not None:
            bucket["post_cost_sharpe_values"].append(float(post_cost_sharpe))
        dsr = _metric_payload(item, "deflated_sharpe_ratio")
        if dsr is not None:
            bucket["deflated_sharpe_ratio_values"].append(float(dsr))
        pbo = _metric_payload(item, "pbo")
        if pbo is not None:
            bucket["pbo_values"].append(float(pbo))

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
