"""Bind one candidate to its target universe, execution assumptions and identity."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ...contracts.candidate_contract import (
    build_candidate_contract_hash, build_portfolio_candidate_contract, build_tested_object_hash,
)
from ...contracts.factory import FactoryBacktestAssumptions
from ...domain.targets import _extract_target_codes_from_payload, _normalize_research_task_contract
from ..backtest_targets import _has_explicit_research_task, _resolve_required_sample_count


@dataclass(slots=True, kw_only=True)
class ScreeningPlan:
    candidate: dict
    strategy_type: str
    thresholds: dict
    evaluated_codes: list[str]
    target_codes: list[str]
    representative_codes: list[str]
    code_source: str
    validation_focus: str
    identity: dict
    assumptions: FactoryBacktestAssumptions
    assumptions_kwargs: dict
    research_task: dict
    has_explicit_research_task: bool
    required_sample_count: int
    target_set: set[str]


def reject_index_targets(candidate: dict, index_targets: list[str]) -> dict:
    # Reject this contract as written; removing members and renormalizing
    # weights here would silently backtest a different candidate.
    return {
        "passed": False, "reason_code": "non_tradable_index_target",
        "reason": "指数不能作为可交易目标: " + ",".join(index_targets),
        "strategy_type": candidate.get("strategy_type") or "unknown",
        "target_codes": _extract_target_codes_from_payload(candidate, limit=40),
        "evaluated_codes": [], "successful_codes": [], "representative_codes": [],
        "evaluated_code_count": 0, "successful_code_count": 0,
        "sample_count": 0, "required_sample_count": 0,
        "code_source": "structural_target_rejection", "primary_layer": "none",
        "code_run_count": 0, "metrics": {}, "skipped_codes": [],
        "failed_codes": [{"code": code, "reason": "non_tradable_index_target"}
                         for code in index_targets],
    }


def prepare_plan(
    candidate: dict,
    get_thresholds: Callable[[str, dict], dict],
    resolve_codes: Callable[[dict], tuple[list[str], list[str], list[str], str, str]],
    build_assumptions: Callable[[dict], FactoryBacktestAssumptions],
) -> ScreeningPlan:
    strategy_type = str(candidate.get("strategy_type") or "unknown")
    thresholds = get_thresholds(strategy_type, candidate)
    evaluated_codes, target_codes, representative_codes, code_source, validation_focus = resolve_codes(candidate)
    contract_snapshot = build_portfolio_candidate_contract(candidate)
    contract_hash = build_candidate_contract_hash(contract=contract_snapshot)
    execution_contract_hash = str(candidate.get("execution_contract_hash") or "").strip() or contract_hash
    tested_object_hash = str(candidate.get("tested_object_hash") or "").strip() or build_tested_object_hash(candidate)
    candidate_identity_signature = str(candidate.get("candidate_identity_signature") or "").strip()
    assumptions = build_assumptions(candidate)
    assumptions_kwargs = assumptions.to_backtest_kwargs()
    research_task = _normalize_research_task_contract(candidate.get("research_task"))
    has_explicit_research_task = _has_explicit_research_task(candidate)
    required_sample_count = _resolve_required_sample_count(
        candidate,
        thresholds=thresholds,
        research_task=research_task,
        validation_focus=validation_focus,
        target_codes=target_codes,
    )
    return ScreeningPlan(
        candidate=candidate,
        strategy_type=strategy_type,
        thresholds=thresholds,
        evaluated_codes=evaluated_codes,
        target_codes=target_codes,
        representative_codes=representative_codes,
        code_source=code_source,
        validation_focus=validation_focus,
        identity={
            "candidate_contract_hash": contract_hash,
            "execution_contract_hash": execution_contract_hash,
            "tested_object_hash": tested_object_hash,
            "candidate_identity_signature": candidate_identity_signature or None,
            "candidate_contract_snapshot": contract_snapshot,
        },
        assumptions=assumptions,
        assumptions_kwargs=assumptions_kwargs,
        research_task=research_task,
        has_explicit_research_task=has_explicit_research_task,
        required_sample_count=required_sample_count,
        target_set=set(target_codes),
    )
