"""Resolve the validation profile and research-protocol adapter."""

from __future__ import annotations

from typing import Any, Optional

from ...contracts.candidate_contract import resolve_candidate_validation_profile
from ...domain.targets import (
    _extract_target_codes_from_payload,
    _normalize_research_task_contract,
)
from ..research_protocol_contract import (
    adapt_research_validation_contract_for_submission,
)
from .normalize import _strategy_payload_value
from .policy import _FACTOR_VALIDATION_TYPES


def _should_route_single_target_bulk_factor_to_trade_profile(
    strategy: dict,
    *,
    research_task: Optional[dict[str, Any]] = None,
    validation_focus: Optional[str] = None,
) -> bool:
    strategy_type = str(strategy.get("strategy_type") or "").strip().lower()
    if strategy_type not in _FACTOR_VALIDATION_TYPES:
        return False
    raw_research_task = (
        research_task or _strategy_payload_value(strategy, "research_task") or strategy.get("research_task") or {}
    )
    if not raw_research_task:
        return False
    normalized_task = _normalize_research_task_contract(raw_research_task)
    resolved_validation_focus = (
        str(validation_focus if validation_focus is not None else normalized_task.get("validation_focus") or "")
        .strip()
        .lower()
    )
    target_codes = _extract_target_codes_from_payload(strategy)
    return (
        str(normalized_task.get("task_source") or "").strip().lower() == "bulk_stock_matrix"
        and resolved_validation_focus == "candidate_target_only"
        and len(target_codes) == 1
    )


def _resolve_validation_profile(strategy: dict) -> dict[str, Any]:
    research_task = _normalize_research_task_contract(
        _strategy_payload_value(strategy, "research_task") or strategy.get("research_task") or {}
    )
    raw_validation_profile = dict(
        _strategy_payload_value(strategy, "validation_profile") or strategy.get("validation_profile") or {}
    )
    research_protocol_adapter = dict(
        _strategy_payload_value(strategy, "research_validation_contract_submission_adapter")
        or strategy.get("research_validation_contract_submission_adapter")
        or {}
    )
    adapter_profile = dict(research_protocol_adapter.get("validation_profile") or {})
    resolved_profile = resolve_candidate_validation_profile(strategy, research_task=research_task)
    profile_name = str(resolved_profile.get("profile") or adapter_profile.get("profile") or "").strip().lower()
    validation_focus = (
        str(resolved_profile.get("validation_focus") or adapter_profile.get("validation_focus") or "")
        .strip()
        .lower()
    )
    primary_validation_layer = (
        str(
            resolved_profile.get("primary_validation_layer")
            or adapter_profile.get("primary_validation_layer")
            or ""
        )
        .strip()
        .lower()
        or "target"
    )
    if profile_name == "factor_rank_validation" and _should_route_single_target_bulk_factor_to_trade_profile(
        strategy,
        research_task=research_task,
        validation_focus=validation_focus,
    ):
        profile_name = "trade_rule_validation"
        primary_validation_layer = "target"
    return {
        "profile": profile_name,
        "validation_focus": validation_focus,
        "primary_validation_layer": primary_validation_layer,
        "research_task": research_task,
        "objective_profile": str(
            raw_validation_profile.get("objective_profile")
            or adapter_profile.get("objective_profile")
            or research_task.get("objective_profile")
            or ""
        )
        .strip()
        .lower()
        or None,
        "trade_density_preference": str(
            raw_validation_profile.get("trade_density_preference")
            or adapter_profile.get("trade_density_preference")
            or research_task.get("trade_density_preference")
            or ""
        )
        .strip()
        .lower()
        or None,
        "entry_selectivity": str(
            raw_validation_profile.get("entry_selectivity") or adapter_profile.get("entry_selectivity") or ""
        )
        .strip()
        .lower()
        or None,
        "regime_required": raw_validation_profile.get("regime_required")
        if raw_validation_profile.get("regime_required") is not None
        else adapter_profile.get("regime_required"),
        "cost_robust_required": raw_validation_profile.get("cost_robust_required")
        if raw_validation_profile.get("cost_robust_required") is not None
        else adapter_profile.get("cost_robust_required"),
    }


def _resolve_research_protocol_submission_adapter(strategy: dict) -> dict[str, Any]:
    adapter = dict(
        _strategy_payload_value(strategy, "research_validation_contract_submission_adapter")
        or strategy.get("research_validation_contract_submission_adapter")
        or {}
    )
    if adapter:
        return adapter
    contract = dict(
        _strategy_payload_value(strategy, "research_validation_contract")
        or strategy.get("research_validation_contract")
        or {}
    )
    if contract:
        return adapt_research_validation_contract_for_submission(contract)
    return {}
