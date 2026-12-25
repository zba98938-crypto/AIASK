"""廉价预筛：任务目标约束、流动性、重复签名与配额。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional
from strategy_factory.domain.target_count_resolver import resolve_target_symbol_limit

from ...domain.strategy_profile import candidate_signature, infer_candidate_strategy_profile
from ...domain.targets import _extract_target_codes_from_payload, _normalize_research_task_contract
from ..backtest_filter import build_target_quality_gate_summary
from .models import (
    GateResult,
    _PIPELINE_RSI_ALIGNMENT_HARD_BLOCK_INTERSECTION,
    _PRE_GATE_FAMILY_QUOTA_DEFAULT,
    _PRE_GATE_MARKET_CAP_THRESHOLDS,
    _PRE_GATE_PER_STOCK_QUOTA_DEFAULT,
    _PRE_GATE_SIGNAL_DENSITY_MAX,
    _PRE_GATE_SIGNAL_DENSITY_MIN,
    _PRE_GATE_TURNOVER_THRESHOLDS,
    _RL_BANDIT_ALIGNMENT_HARD_BLOCK_COVERAGE,
    _RL_BANDIT_ALIGNMENT_HARD_BLOCK_INTERSECTION,
    _RL_BANDIT_VOLATILITY_BREAKOUT_ALIGNMENT_HARD_BLOCK_INTERSECTION,
    _RL_BANDIT_VOLATILITY_BREAKOUT_ALIGNMENT_MIN_TARGET_COUNT,
    _safe_float,
)
from .targets import (
    _candidate_constraint_check,
    _candidate_tags,
    _is_pipeline_staged_rsi_candidate,
    _is_rl_bandit_momentum_candidate,
    _is_rl_bandit_volatility_breakout_candidate,
    _is_targeted_snapshot_candidate,
    _resolve_gate_1_codes,
)


def _per_stock_quota_increment(candidate: dict, research_task: dict, target_codes: list[str]) -> float:
    count = len(list(target_codes or []))
    if count <= 1:
        return 1.0

    task_source = str(research_task.get("task_source") or "").strip().lower()
    validation_focus = str(research_task.get("validation_focus") or "").strip().lower()
    if task_source == "bulk_stock_matrix":
        return 1.0
    if validation_focus in {"candidate_target_only", "event_target_only"}:
        return 0.5 if count >= 4 else 0.75
    if count >= 4:
        return 0.5
    if count >= 3:
        return 0.65
    return 0.8


def _collect_symbol_summaries(candidate: dict, research_task: dict) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for source in (candidate, research_task, dict(research_task.get("stock_pool") or {})):
        if not isinstance(source, dict):
            continue
        for key in (
            "source_symbol_summary",
            "target_symbol_summary",
            "source_symbol_summaries",
            "target_symbol_summaries",
            "symbol_summaries",
        ):
            payload = source.get(key)
            if isinstance(payload, dict):
                summaries.append(dict(payload))
            elif isinstance(payload, list):
                summaries.extend(dict(item) for item in payload if isinstance(item, dict))
    return summaries


def _resolve_liquidity_requirement(candidate: dict, research_task: dict, target_codes: list[str]) -> str:
    explicit = str(
        candidate.get("liquidity_requirement")
        or research_task.get("liquidity_requirement")
        or candidate.get("market_liquidity_requirement")
        or ""
    ).strip().lower()
    if explicit in {"high", "medium", "low", "all"}:
        return explicit
    return "medium" if len(target_codes) <= 1 else "low"


def _estimate_liquidity_proxy(candidate: dict, research_task: dict, target_codes: list[str]) -> dict[str, Any]:
    summaries = _collect_symbol_summaries(candidate, research_task)
    if not summaries:
        return {"available": False, "proxy_kind": None, "proxy_value": None}

    target_set = {str(code).strip() for code in list(target_codes or []) if str(code).strip()}
    matched = [
        summary
        for summary in summaries
        if not target_set
        or not str(summary.get("code") or summary.get("symbol") or summary.get("stock_code") or "").strip()
        or str(summary.get("code") or summary.get("symbol") or summary.get("stock_code") or "").strip() in target_set
    ]
    if not matched:
        matched = summaries

    turnover_values = []
    for summary in matched:
        for metric in ("avg_daily_turnover", "daily_turnover", "avg_turnover", "turnover", "amount"):
            value = _safe_float(summary.get(metric), 0.0)
            if value > 0:
                turnover_values.append(value)
                break
    if turnover_values:
        return {
            "available": True,
            "proxy_kind": "avg_daily_turnover",
            "proxy_value": min(turnover_values),
        }

    market_caps = [_safe_float(summary.get("market_cap"), 0.0) for summary in matched]
    market_caps = [value for value in market_caps if value > 0]
    if market_caps:
        return {
            "available": True,
            "proxy_kind": "market_cap",
            "proxy_value": min(market_caps),
        }

    return {"available": False, "proxy_kind": None, "proxy_value": None}

def _liquidity_threshold(requirement: str, proxy_kind: Optional[str]) -> float:
    requirement = str(requirement or "all").strip().lower() or "all"
    if requirement == "all":
        return 0.0
    if proxy_kind == "avg_daily_turnover":
        return float(_PRE_GATE_TURNOVER_THRESHOLDS.get(requirement, 0.0) or 0.0)
    return float(_PRE_GATE_MARKET_CAP_THRESHOLDS.get(requirement, 0.0) or 0.0)


def _estimate_signal_density(strategy_type: str, params: dict[str, Any]) -> float:
    strategy_type = str(strategy_type or "").strip().lower()
    lookback = max(2, int(params.get("lookback", params.get("period", 20)) or 20))
    threshold = max(0.005, _safe_float(params.get("threshold", 0.02), 0.02))
    if strategy_type == "ma_cross":
        short_period = max(2, int(params.get("short_period", 5) or 5))
        long_period = max(short_period + 1, int(params.get("long_period", 20) or 20))
        return round(252.0 / max((short_period + long_period) / 2.0, 4.0), 4)
    if strategy_type in {"momentum", "volatility_breakout", "event_structure_breakout", "north_capital_track"}:
        density = 252.0 / max(float(lookback), 3.0)
        density *= max(0.35, min(1.8, 0.02 / threshold))
        if strategy_type == "event_structure_breakout":
            density *= 0.72
        return round(density, 4)
    if strategy_type in {"rsi", "gap_fill", "mean_reversion_short"}:
        period = max(2, int(params.get("rsi_period", 14) or 14))
        band_width = max(5.0, _safe_float(params.get("overbought", 70), 70.0) - _safe_float(params.get("oversold", 30), 30.0))
        density = 252.0 / max(period * 0.75, 2.0)
        density *= max(0.5, min(1.5, 40.0 / band_width))
        return round(density, 4)
    if strategy_type in {"value_factor", "quality_factor", "growth_factor", "multi_factor", "sector_rotation"}:
        return round(252.0 / max(lookback * 0.45, 8.0), 4)
    if strategy_type in {"macro_timing", "margin_divergence"}:
        return round(252.0 / max(lookback * 1.1, 6.0), 4)
    return 12.0


@dataclass(frozen=True)
class _ScreenContext:
    research_task: dict
    strategy_type: str
    target_codes: list[str]
    raw_target_codes: list[str]
    allowed_strategy_types: set[str]
    signature: str
    task_source: str
    candidate_family: str
    family_used_before: int
    per_stock_quota_increment: float
    stock_quota_snapshot: dict
    coverage_ratio: float | None
    intersection_ratio: float | None
    validation_focus: str
    targeted_snapshot: bool
    target_quality_summary: dict
    resolved_target_sample_count: int | None
    planned_target_sample_count: int | None
    min_target_sample_count: int
    raw_user_contract: dict


def _screen_context(payload: dict, family_counts, stock_counts) -> _ScreenContext:
    raw_research_task = dict(payload.get("research_task") or {})
    # PR-E (Phase 3, 2026-05-24): capture the operator-supplied
    # ``target_alignment_contract`` *before* normalize. Normalize will
    # always synthesize a default contract from ``target_symbols`` /
    # ``strategy_type``, which would mask the operator's explicit cap.
    # Gate priority #1 must look at the *raw* contract, not the
    # synthesized one.
    raw_user_contract = (
        raw_research_task.get("target_alignment_contract")
        or payload.get("target_alignment_contract")
        or {}
    )
    research_task = _normalize_research_task_contract(raw_research_task)
    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    # PR-E: ``target_codes`` keeps the legacy 12-cap so quota/snapshot
    # bookkeeping stays untouched. The *real* count for the dynamic
    # limit check is derived separately below from the unbounded payload.
    target_codes = _extract_target_codes_from_payload(payload, limit=12)
    raw_target_codes = _extract_target_codes_from_payload(payload, limit=64)
    tags = _candidate_tags(payload)
    allowed_strategy_types = {
        str(item).strip().lower()
        for item in list(research_task.get("allowed_strategy_types") or [])
        if str(item).strip()
    }
    signature = candidate_signature(payload)
    task_source = str(research_task.get("task_source") or "").strip().lower()
    strategy_profile = infer_candidate_strategy_profile(payload, research_task=research_task)
    candidate_family = str(
        payload.get("candidate_family")
        or strategy_profile.get("strategy_family")
        or strategy_type
        or "unknown"
    ).strip().lower() or "unknown"
    family_used_before = int((family_counts or {}).get(candidate_family) or 0)
    per_stock_quota_increment = _per_stock_quota_increment(payload, research_task, target_codes)
    stock_quota_snapshot = {
        code: round(_safe_float((stock_counts or {}).get(code), 0.0), 4)
        for code in target_codes
    }
    constraint_check = _candidate_constraint_check(payload)
    coverage_ratio_raw = constraint_check.get("coverage_ratio")
    intersection_ratio_raw = constraint_check.get("intersection_ratio")
    coverage_ratio = None if coverage_ratio_raw is None else round(_safe_float(coverage_ratio_raw, 0.0), 4)
    intersection_ratio = None if intersection_ratio_raw is None else round(_safe_float(intersection_ratio_raw, 0.0), 4)
    validation_focus = str(research_task.get("validation_focus") or "").strip().lower()
    targeted_snapshot = _is_targeted_snapshot_candidate(
        payload,
        research_task,
        tags=tags,
        target_count=len(target_codes),
        validation_focus=validation_focus,
    )
    target_quality_summary = build_target_quality_gate_summary(payload)
    explicit_target_sample_count = None
    if targeted_snapshot:
        explicit_raw = (
            payload.get("gate_1_representative_count")
            or research_task.get("gate_1_representative_count")
        )
        if explicit_raw is not None:
            try:
                explicit_target_sample_count = max(1, int(explicit_raw))
            except Exception:
                explicit_target_sample_count = None
    resolved_target_sample_count = len(_resolve_gate_1_codes(payload)[1]) if targeted_snapshot else None
    planned_target_sample_count = (
        explicit_target_sample_count
        if explicit_target_sample_count is not None
        else resolved_target_sample_count
    )
    min_target_sample_count = int(target_quality_summary.get("min_target_sample_count") or 0)
    return _ScreenContext(
        research_task=research_task,
        strategy_type=strategy_type,
        target_codes=target_codes,
        raw_target_codes=raw_target_codes,
        allowed_strategy_types=allowed_strategy_types,
        signature=signature,
        task_source=task_source,
        candidate_family=candidate_family,
        family_used_before=family_used_before,
        per_stock_quota_increment=per_stock_quota_increment,
        stock_quota_snapshot=stock_quota_snapshot,
        coverage_ratio=coverage_ratio,
        intersection_ratio=intersection_ratio,
        validation_focus=validation_focus,
        targeted_snapshot=targeted_snapshot,
        target_quality_summary=target_quality_summary,
        resolved_target_sample_count=resolved_target_sample_count,
        planned_target_sample_count=planned_target_sample_count,
        min_target_sample_count=min_target_sample_count,
        raw_user_contract=raw_user_contract,
    )


def _target_rejections(payload: dict, ctx: _ScreenContext) -> list[str]:
    reasons: list[str] = []
    if ctx.allowed_strategy_types and ctx.strategy_type and ctx.strategy_type not in ctx.allowed_strategy_types:
        reasons.append("outside_allowed_strategy_types")
    if ctx.task_source == "bulk_stock_matrix":
        if not ctx.target_codes:
            reasons.append("bulk_stock_matrix_missing_target_symbols")
        elif len(ctx.target_codes) != 1:
            reasons.append("bulk_stock_matrix_requires_single_target")
    elif ctx.task_source == "event_driven" and not ctx.target_codes:
        reasons.append("event_task_missing_target_symbols")

    # PR-E (Phase 3, 2026-05-24): replace the hardcoded ``> 12`` check
    # with the canonical ``resolve_target_symbol_limit`` so:
    #   - ``snapshot`` and other legacy task_sources still cap at 12;
    #   - ``event_driven`` honors the dynamic feature flag (defaults to
    #     12 in 5a, allows up to 30 in 5b);
    #   - operators see the *actual* limit in the reject reason.
    #
    # Resolution priority (matches plan §6 Phase 3):
    #   1. operator-supplied target_alignment_contract.max_candidate_target_symbols
    #      (raw, pre-normalize — see ``raw_user_contract`` above)
    #   2. research_task.target_symbol_limit (rare; legacy override)
    #   3. resolve_target_symbol_limit(task_source=...)
    #
    # Why we use ``raw_user_contract`` instead of the normalized one:
    # ``_normalize_research_task_contract`` always synthesizes a default
    # ``target_alignment_contract`` from ``target_symbols`` /
    # ``strategy_type`` (typically capping at 8 for event_targeted,
    # 4 for snapshot pipelines). Reading the normalized contract would
    # mean the gate's "5b allow 30" path can never be reached because
    # the synthesized cap of 8 always wins priority #1.
    contract_cap = 0
    try:
        contract_cap = int((ctx.raw_user_contract or {}).get("max_candidate_target_symbols") or 0)
    except (TypeError, ValueError):
        contract_cap = 0

    explicit_limit = 0
    explicit_raw = ctx.research_task.get("target_symbol_limit") or payload.get("target_symbol_limit")
    if explicit_raw is not None:
        try:
            explicit_limit = int(explicit_raw)
        except (TypeError, ValueError):
            explicit_limit = 0

    fallback_limit = resolve_target_symbol_limit(
        task_source=ctx.task_source,
        validation_focus=ctx.validation_focus,
    )

    target_symbol_limit = max(
        1,
        contract_cap if contract_cap > 0 else (explicit_limit if explicit_limit > 0 else fallback_limit),
    )

    if len(ctx.target_codes) > target_symbol_limit:
        reasons.append(
            f"target_symbol_count_exceeds_limit:{target_symbol_limit}"
        )
    elif len(ctx.raw_target_codes) > target_symbol_limit:
        # ``target_codes`` is already capped at 12 by the legacy extractor;
        # if the raw payload would have exceeded the dynamic limit, we
        # still surface the violation so 5b operators (limit > 12) see
        # the real reject.
        reasons.append(
            f"target_symbol_count_exceeds_limit:{target_symbol_limit}"
        )
    if (
        ctx.targeted_snapshot
        and "target_universe_alignment_too_low" in list(ctx.target_quality_summary.get("reasons") or [])
    ):
        reasons.append("target_universe_alignment_too_low")
    if (
        ctx.targeted_snapshot
        and ctx.planned_target_sample_count is not None
        and ctx.min_target_sample_count > 0
        and ctx.planned_target_sample_count < ctx.min_target_sample_count
    ):
        reasons.append("target_sample_sufficiency_too_low")
    if (
        ctx.targeted_snapshot
        and _is_rl_bandit_momentum_candidate(payload, ctx.research_task)
        and ctx.coverage_ratio is not None
        and ctx.coverage_ratio <= _RL_BANDIT_ALIGNMENT_HARD_BLOCK_COVERAGE
        and (
            ctx.intersection_ratio is None
            or ctx.intersection_ratio <= _RL_BANDIT_ALIGNMENT_HARD_BLOCK_INTERSECTION
        )
        and "target_universe_alignment_too_low" not in reasons
    ):
        reasons.append("target_universe_alignment_too_low")
    if (
        ctx.targeted_snapshot
        and len(ctx.target_codes) >= 6
        and _is_pipeline_staged_rsi_candidate(payload, ctx.research_task)
        and ctx.intersection_ratio is not None
        and ctx.intersection_ratio <= _PIPELINE_RSI_ALIGNMENT_HARD_BLOCK_INTERSECTION
        and "target_universe_alignment_too_low" not in reasons
    ):
        reasons.append("target_universe_alignment_too_low")
    if (
        ctx.targeted_snapshot
        and len(ctx.target_codes) >= _RL_BANDIT_VOLATILITY_BREAKOUT_ALIGNMENT_MIN_TARGET_COUNT
        and _is_rl_bandit_volatility_breakout_candidate(payload, ctx.research_task)
        and ctx.intersection_ratio is not None
        and ctx.intersection_ratio <= _RL_BANDIT_VOLATILITY_BREAKOUT_ALIGNMENT_HARD_BLOCK_INTERSECTION
        and "target_universe_alignment_too_low" not in reasons
    ):
        reasons.append("target_universe_alignment_too_low")
    return reasons


def pre_gate_screen(
    candidate: dict,
    *,
    seen_signatures: Optional[set[str]] = None,
    family_counts: Optional[Dict[str, int]] = None,
    stock_counts: Optional[Dict[str, int]] = None,
    family_quota_limit: int = _PRE_GATE_FAMILY_QUOTA_DEFAULT,
    per_stock_quota_limit: int = _PRE_GATE_PER_STOCK_QUOTA_DEFAULT,
) -> GateResult:
    """廉价预筛：约束任务类型一致性、单股矩阵目标完整性与重复候选。"""
    payload = dict(candidate or {})
    ctx = _screen_context(payload, family_counts, stock_counts)
    reasons = _target_rejections(payload, ctx)
    if seen_signatures is not None:
        if ctx.signature in seen_signatures:
            reasons.append("duplicate_candidate_signature")
        else:
            seen_signatures.add(ctx.signature)

    liquidity_requirement = _resolve_liquidity_requirement(payload, ctx.research_task, ctx.target_codes)
    liquidity = _estimate_liquidity_proxy(payload, ctx.research_task, ctx.target_codes)
    liquidity_threshold = _liquidity_threshold(liquidity_requirement, liquidity.get("proxy_kind"))
    liquidity_value = _safe_float(liquidity.get("proxy_value"), 0.0)
    if liquidity.get("available") and liquidity_threshold > 0 and 0 < liquidity_value < liquidity_threshold:
        reasons.append("liquidity_below_requirement")

    signal_density = _estimate_signal_density(ctx.strategy_type, dict(payload.get("params") or {}))
    if signal_density < _PRE_GATE_SIGNAL_DENSITY_MIN:
        reasons.append("signal_density_too_sparse")
    elif signal_density > _PRE_GATE_SIGNAL_DENSITY_MAX:
        reasons.append("signal_density_too_dense")

    if family_counts is not None and ctx.family_used_before >= max(1, int(family_quota_limit or 1)):
        reasons.append("family_quota_exceeded")

    per_stock_quota_hit = [
        code
        for code in ctx.target_codes
        if _safe_float((stock_counts or {}).get(code), 0.0) >= max(1, int(per_stock_quota_limit or 1))
    ]
    if per_stock_quota_hit:
        reasons.append("per_stock_quota_exceeded")

    if not reasons:
        if family_counts is not None:
            family_counts[ctx.candidate_family] = ctx.family_used_before + 1
        if stock_counts is not None:
            for code in ctx.target_codes:
                stock_counts[code] = round(
                    _safe_float(stock_counts.get(code), 0.0) + ctx.per_stock_quota_increment,
                    4,
                )

    return GateResult(
        passed=len(reasons) == 0,
        gate="pre_gate",
        reasons=reasons,
        metrics={
            "task_source": ctx.task_source or None,
            "target_symbol_count": len(ctx.target_codes),
            "target_symbols": ctx.target_codes,
            "allowed_strategy_types": sorted(ctx.allowed_strategy_types),
            "candidate_signature": ctx.signature,
            "candidate_family": ctx.candidate_family,
            "coverage_ratio": ctx.coverage_ratio,
            "intersection_ratio": ctx.intersection_ratio,
            "target_quality_summary": dict(ctx.target_quality_summary),
            "planned_target_sample_count": ctx.planned_target_sample_count,
            "resolved_target_sample_count": ctx.resolved_target_sample_count,
            "min_target_sample_count": ctx.min_target_sample_count,
            "family_quota_limit": max(1, int(family_quota_limit or 1)),
            "family_quota_used_before": ctx.family_used_before,
            "per_stock_quota_limit": max(1, int(per_stock_quota_limit or 1)),
            "per_stock_quota_used_before": ctx.stock_quota_snapshot,
            "per_stock_quota_increment": ctx.per_stock_quota_increment,
            "per_stock_quota_hit_symbols": per_stock_quota_hit,
            "liquidity_requirement": liquidity_requirement,
            "liquidity_proxy_available": bool(liquidity.get("available")),
            "liquidity_proxy_kind": liquidity.get("proxy_kind"),
            "liquidity_proxy_value": liquidity.get("proxy_value"),
            "liquidity_threshold": liquidity_threshold,
            "signal_density_estimate": signal_density,
            "signal_density_min": _PRE_GATE_SIGNAL_DENSITY_MIN,
            "signal_density_max": _PRE_GATE_SIGNAL_DENSITY_MAX,
        },
    )
