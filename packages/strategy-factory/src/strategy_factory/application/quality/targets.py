"""抽样范围、目标股票和候选来源。"""
from __future__ import annotations

from typing import Any, Optional

from ...domain.constants import GATE1_REPRESENTATIVE_COUNT, REPRESENTATIVE_STOCKS
from ...domain.targets import (
    _build_target_alignment_contract,
    _extract_target_codes_from_payload,
    _normalize_research_task_contract,
    _normalize_target_codes,
)
from .models import (
    _PIPELINE_MA_CROSS_GATE1_REPRESENTATIVE_FLOOR,
    _PIPELINE_RSI_GATE1_REPRESENTATIVE_FLOOR,
    _compat_setting,
)


def _is_bulk_stock_matrix_candidate(candidate: dict) -> bool:
    payload = dict(candidate or {})
    research_task = dict(payload.get("research_task") or {})
    task_source = str(
        research_task.get("task_source")
        or payload.get("task_source")
        or payload.get("generator_mode")
        or ""
    ).strip().lower()
    return task_source == "bulk_stock_matrix"


def _resolve_gate_1_representative_count(candidate: dict, default_count: int) -> int:
    payload = dict(candidate or {})
    research_task = dict(payload.get("research_task") or {})
    normalized_task = _normalize_research_task_contract(research_task)
    explicit = (
        payload.get("gate_1_representative_count")
        or research_task.get("gate_1_representative_count")
    )
    if explicit is not None:
        try:
            resolved = max(1, int(explicit))
        except Exception:
            resolved = max(1, int(default_count or 1))
    elif _is_bulk_stock_matrix_candidate(payload):
        resolved = 1
    else:
        resolved = max(1, int(default_count or 1))

    target_count = len(_extract_target_codes_from_payload(payload, limit=12))
    validation_focus = str(normalized_task.get("validation_focus") or "").strip().lower()
    target_alignment_contract = _build_target_alignment_contract(normalized_task, candidate=payload)
    min_target_sample_count = int(target_alignment_contract.get("min_target_sample_count") or 0)
    if (
        target_count > 1
        and _is_targeted_snapshot_candidate(
            payload,
            normalized_task,
            target_count=target_count,
            validation_focus=validation_focus,
        )
        and min_target_sample_count > 0
    ):
        resolved = max(resolved, min(target_count, min_target_sample_count))
    if (
        target_count > 1
        and _is_targeted_snapshot_candidate(
            payload,
            normalized_task,
            target_count=target_count,
            validation_focus=validation_focus,
        )
        and _is_pipeline_staged_ma_cross_candidate(payload, normalized_task)
    ):
        # Snapshot basket ma_cross routinely looked strong on a single-stock fast screen
        # and then collapsed once Gate-2 evaluated the whole basket. Widen the Gate-1
        # sample so these fragile candidates are filtered earlier.
        resolved = max(
            resolved,
            min(target_count, _PIPELINE_MA_CROSS_GATE1_REPRESENTATIVE_FLOOR),
        )

    if (
        target_count > 1
        and _is_targeted_snapshot_candidate(
            payload,
            normalized_task,
            target_count=target_count,
            validation_focus=validation_focus,
        )
        and _is_pipeline_staged_rsi_candidate(payload, normalized_task)
    ):
        # Snapshot basket RSI has become the main Gate-2 leak source. We now force a
        # wider target sample so Gate-1 can expose low-overlap / low-stability
        # baskets before they consume full-backtest capacity.
        resolved = max(
            resolved,
            min(target_count, _PIPELINE_RSI_GATE1_REPRESENTATIVE_FLOOR),
        )

    return resolved


def _resolve_gate_1_codes(
    candidate: dict,
) -> tuple[list[str], list[str], str, str, dict[str, Any]]:
    def _preferred_target_order(payload: dict) -> list[str]:
        params = dict(payload.get("params") or {})
        envelope = dict(payload.get("resolved_candidate_envelope") or {})
        preferred = []
        for source in (
            payload.get("requested_target_symbols"),
            params.get("requested_target_symbols"),
            envelope.get("requested_target_symbols"),
        ):
            preferred.extend(_normalize_target_codes(source, limit=12))
        return list(dict.fromkeys(preferred))

    def _apply_preferred_order(codes: list[str], preferred: list[str]) -> list[str]:
        if not codes or not preferred:
            return list(codes)
        preferred_set = set(codes)
        ordered = [code for code in preferred if code in preferred_set]
        ordered.extend(code for code in codes if code not in ordered)
        return ordered

    representative_stocks = list(_compat_setting("REPRESENTATIVE_STOCKS", REPRESENTATIVE_STOCKS))
    representative_count = _resolve_gate_1_representative_count(
        candidate,
        int(_compat_setting("GATE1_REPRESENTATIVE_COUNT", GATE1_REPRESENTATIVE_COUNT) or GATE1_REPRESENTATIVE_COUNT),
    )
    research_task = _normalize_research_task_contract(candidate.get("research_task"))
    validation_focus = str(research_task.get("validation_focus") or "target_plus_representative").strip().lower()
    target_codes = _extract_target_codes_from_payload(candidate, limit=max(representative_count, 12))
    target_codes = _apply_preferred_order(target_codes, _preferred_target_order(dict(candidate or {})))
    prioritized_target_codes = list(target_codes[:representative_count])
    padded_representatives = [code for code in representative_stocks if code not in prioritized_target_codes]
    if validation_focus == "event_target_only" and prioritized_target_codes:
        codes = list(prioritized_target_codes)
        code_source = "event_target_only"
    else:
        codes = list(dict.fromkeys([*prioritized_target_codes, *padded_representatives]))[
            : max(representative_count, len(prioritized_target_codes))
        ]
        code_source = "candidate_target_symbols" if prioritized_target_codes else "representative_only"
    return codes, prioritized_target_codes, code_source, validation_focus, research_task


def _collect_gate_1_preload_codes(candidates: list[dict]) -> list[str]:
    ordered_codes: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        codes, _target_codes, _code_source, _validation_focus, _research_task = _resolve_gate_1_codes(candidate)
        for code in codes:
            if code in seen:
                continue
            seen.add(code)
            ordered_codes.append(code)
    return ordered_codes


def _candidate_constraint_check(candidate: dict) -> dict[str, Any]:
    payload = dict(candidate or {})
    for source in (
        payload,
        dict(payload.get("params") or {}),
        _normalize_research_task_contract(payload.get("research_task") or {}),
    ):
        constraint_check = source.get("constraint_check")
        if isinstance(constraint_check, dict) and constraint_check:
            return dict(constraint_check)
    return {}


def _candidate_tags(candidate: dict) -> set[str]:
    payload = dict(candidate or {})
    return {
        str(tag).strip().lower()
        for tag in list(payload.get("tags") or [])
        if str(tag).strip()
    }


def _candidate_generation_mode(candidate: dict, research_task: Optional[dict] = None) -> str:
    payload = dict(candidate or {})
    normalized_task = _normalize_research_task_contract(research_task or payload.get("research_task") or {})
    dsl_metadata = dict((dict((payload.get("params") or {}).get("dsl") or {}).get("metadata") or {}))
    strategy_profile = dict(dsl_metadata.get("strategy_profile") or {})
    candidate_provenance = dict(payload.get("candidate_provenance") or {})
    generation_reason = dict(payload.get("generation_reason") or {})
    for source in (
        payload,
        dict(payload.get("params") or {}),
        normalized_task,
        strategy_profile,
        candidate_provenance,
        generation_reason,
    ):
        if not isinstance(source, dict):
            continue
        for key in ("generator_type", "generator_mode"):
            value = str(source.get(key) or "").strip().lower()
            if value:
                return value
    return ""


def _is_targeted_snapshot_candidate(
    candidate: dict,
    research_task: Optional[dict] = None,
    *,
    tags: Optional[set[str]] = None,
    target_count: Optional[int] = None,
    validation_focus: Optional[str] = None,
) -> bool:
    payload = dict(candidate or {})
    normalized_task = _normalize_research_task_contract(research_task or payload.get("research_task") or {})
    resolved_tags = tags if tags is not None else _candidate_tags(payload)
    candidate_target_count = int(target_count if target_count is not None else len(_extract_target_codes_from_payload(payload, limit=12)))
    task_target_count = len(list(normalized_task.get("target_symbols") or []))
    resolved_target_count = max(candidate_target_count, task_target_count)
    resolved_validation_focus = str(
        validation_focus if validation_focus is not None else normalized_task.get("validation_focus") or ""
    ).strip().lower()
    task_source = str(
        normalized_task.get("task_source")
        or payload.get("task_source")
        or payload.get("generator_mode")
        or ""
    ).strip().lower()
    return (
        task_source == "snapshot"
        and resolved_target_count > 0
        and (
            "targeted_universe" in resolved_tags
            or resolved_validation_focus in {"candidate_target_only", "event_target_only", "target_plus_representative"}
        )
    )


def _is_pipeline_staged_ma_cross_candidate(candidate: dict, research_task: Optional[dict] = None) -> bool:
    payload = dict(candidate or {})
    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    generation_mode = _candidate_generation_mode(payload, research_task)
    tags = _candidate_tags(payload)
    return strategy_type == "ma_cross" and (
        generation_mode == "pipeline_staged"
        or "pipeline_staged" in tags
        or "generator_pipeline_staged" in tags
    )


def _is_pipeline_staged_rsi_candidate(candidate: dict, research_task: Optional[dict] = None) -> bool:
    payload = dict(candidate or {})
    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    generation_mode = _candidate_generation_mode(payload, research_task)
    tags = _candidate_tags(payload)
    return strategy_type == "rsi" and (
        generation_mode == "pipeline_staged"
        or "pipeline_staged" in tags
        or "generator_pipeline_staged" in tags
    )

def _is_rl_bandit_momentum_candidate(candidate: dict, research_task: Optional[dict] = None) -> bool:
    payload = dict(candidate or {})
    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    generation_mode = _candidate_generation_mode(payload, research_task)
    tags = _candidate_tags(payload)
    return strategy_type == "momentum" and (
        generation_mode == "rl_bandit"
        or "generator_rl_bandit" in tags
        or "rl_bandit" in tags
        or "rl_evolved" in tags
    )


def _is_rl_bandit_volatility_breakout_candidate(candidate: dict, research_task: Optional[dict] = None) -> bool:
    payload = dict(candidate or {})
    strategy_type = str(payload.get("strategy_type") or "").strip().lower()
    generation_mode = _candidate_generation_mode(payload, research_task)
    tags = _candidate_tags(payload)
    return strategy_type == "volatility_breakout" and (
        generation_mode == "rl_bandit"
        or "generator_rl_bandit" in tags
        or "rl_bandit" in tags
        or "rl_evolved" in tags
    )
