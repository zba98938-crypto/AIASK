"""Resolve target pools, generators, holding windows and candidate families."""
from __future__ import annotations

from typing import Any

from ...domain.targets import _normalize_target_codes
from .inputs import (
    _safe_int,
    normalize_text,
)


def _resolve_research_task_source(payload: dict[str, Any] | None) -> str:
    item = dict(payload or {})
    research_task = dict(item.get("research_task") or {})
    return normalize_text(item.get("task_source") or research_task.get("task_source"))


def extract_target_pool_id(payload: dict[str, Any] | None) -> str | None:
    item = dict(payload or {})
    contract_snapshot = dict(item.get("candidate_contract_snapshot") or {})
    targeting = dict(contract_snapshot.get("targeting") or {})
    params = dict(item.get("params") or {})
    candidate_provenance = dict(params.get("candidate_provenance") or {})
    research_task = dict(item.get("research_task") or {})

    for value in (
        item.get("target_pool_id"),
        targeting.get("target_pool_id"),
        candidate_provenance.get("target_pool_id"),
        params.get("target_pool_id"),
        research_task.get("target_pool_id"),
    ):
        token = str(value or "").strip()
        if token:
            return token
    return None


def derive_target_pool_id(payload: dict[str, Any] | None) -> str | None:
    explicit = extract_target_pool_id(payload)
    if explicit:
        return explicit

    item = dict(payload or {})
    research_task = dict(item.get("research_task") or {})
    event_context = dict(item.get("event_context") or research_task.get("event_context") or {})

    for value in (
        item.get("theme_code"),
        research_task.get("theme_code"),
        event_context.get("theme_code"),
        item.get("event_id"),
        research_task.get("event_id"),
        event_context.get("event_id"),
    ):
        token = str(value or "").strip()
        if token:
            return token

    stock_pool = dict(item.get("stock_pool") or research_task.get("stock_pool") or {})
    selection_mode = str(stock_pool.get("selection_mode") or "").strip().lower()
    symbols = _normalize_target_codes(
        [
            stock_pool.get("symbols"),
            stock_pool.get("target_symbols"),
            item.get("target_symbols"),
            research_task.get("target_symbols"),
            event_context.get("target_symbols"),
        ],
        limit=12,
    )
    if selection_mode and symbols:
        return f"{selection_mode}:{','.join(symbols)}"
    if symbols:
        return f"symbols:{','.join(symbols)}"
    return None


def extract_generator_mode(payload: dict[str, Any] | None) -> str | None:
    item = dict(payload or {})
    research_task = dict(item.get("research_task") or {})
    params = dict(item.get("params") or {})
    candidate_provenance = dict(params.get("candidate_provenance") or {})
    strategy_profile = dict(item.get("strategy_profile") or {})
    for value in (
        item.get("generator_mode"),
        item.get("generator_type"),
        research_task.get("generator_mode"),
        research_task.get("generator_type"),
        candidate_provenance.get("generator_mode"),
        candidate_provenance.get("generator_type"),
        params.get("generator_mode"),
        strategy_profile.get("generator_mode"),
    ):
        token = normalize_text(value)
        if token:
            return token
    task_source = _resolve_research_task_source(item)
    if task_source == "snapshot":
        return "rule"
    return None


def extract_holding_bucket(payload: dict[str, Any] | None) -> str | None:
    item = dict(payload or {})
    research_task = dict(item.get("research_task") or {})
    params = dict(item.get("params") or {})
    candidate_provenance = dict(params.get("candidate_provenance") or item.get("candidate_provenance") or {})
    strategy_profile = dict(item.get("strategy_profile") or {})
    for value in (
        item.get("holding_period_bucket"),
        strategy_profile.get("holding_period_bucket"),
        candidate_provenance.get("holding_period_bucket"),
        params.get("holding_period_bucket"),
        research_task.get("holding_period_bucket"),
    ):
        token = normalize_text(value)
        if token:
            return token

    holding_horizon = dict(
        item.get("holding_horizon")
        or params.get("holding_horizon")
        or research_task.get("holding_window")
        or {}
    )
    max_days = _safe_int(
        holding_horizon.get("max_days") or holding_horizon.get("alpha_half_life")
    )
    if max_days > 0:
        if max_days <= 5:
            return "short"
        if max_days <= 20:
            return "medium"
        return "long"

    strategy_type = normalize_text(
        item.get("strategy_type")
        or research_task.get("candidate_family")
        or research_task.get("strategy_type")
    )
    if strategy_type in {"momentum", "rsi", "volatility_breakout", "gap_fill", "mean_reversion_short"}:
        return "short"
    if strategy_type in {"value_factor"}:
        return "long"
    if strategy_type:
        return "medium"
    return None


def extract_feedback_families(payload: dict[str, Any] | None) -> list[str]:
    item = dict(payload or {})
    params = dict(item.get("params") or {})
    provenance = dict(params.get("candidate_provenance") or item.get("candidate_provenance") or {})
    research_task = dict(item.get("research_task") or {})
    strategy_profile = dict(item.get("strategy_profile") or {})

    families: list[str] = []

    def _append(value: Any) -> None:
        token = normalize_text(value)
        if token and token not in families:
            families.append(token)

    def _append_list(values: Any) -> None:
        if isinstance(values, (list, tuple, set)):
            for value in values:
                _append(value)
            return
        if values not in (None, "", [], {}):
            _append(values)

    for source in (item, research_task, provenance, params, strategy_profile):
        if not isinstance(source, dict):
            continue
        for key in ("candidate_family", "family", "strategy_family", "strategy_type"):
            _append(source.get(key))
        for key in ("strategy_preferences", "preferred_strategy_types", "allowed_strategy_types"):
            _append_list(source.get(key))
    return families
