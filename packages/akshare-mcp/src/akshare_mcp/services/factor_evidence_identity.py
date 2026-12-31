"""Bind mined factor history to its formula and evaluation contract, not its label."""
from __future__ import annotations

from typing import Any

from aiask_quant_core.factor_evidence import (
    VERSION as VERSION,
    KEY_PREFIX as KEY_PREFIX,
    build_factor_evidence_identity as build_factor_evidence_identity,
    check_factor_evidence_identity,
)


def requires_bound_evidence(candidate: dict[str, Any]) -> bool:
    """Mined/DSL records require a formula-bound key before pool consumption.

    Built-in factor rows are evaluated by their own calculators and remain
    outside this contract.  A mined display label (``gp_factor_6`` etc.) is
    never sufficient evidence because labels have historically been reused.
    """
    name = str(candidate.get("name") or "").strip().lower()
    engine = str(candidate.get("generation_engine") or "").strip().lower()
    return (
        name.startswith(("gp_", "mcts_", "rl_"))
        or engine.startswith(("gp", "mcts", "rl"))
        or str(candidate.get("expression_dsl") or "").strip() != ""
        and str(candidate.get("family") or "").strip().lower() == "custom"
    )


def resolve_factor_evidence_identity(candidate: dict[str, Any], evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reject absent, tampered or different-formula history without alias fallback."""
    from .factor_candidate_compiler import compile_factor_candidate

    result = evidence if evidence is not None else candidate.get("validation_summary") or {}
    if not isinstance(result, dict) or not isinstance(result.get("persisted_outputs", {}), dict):
        return {"status": "invalid", "reason": "factor_evidence_identity_invalid"}
    outputs = result.get("persisted_outputs") or {}
    compile_payload = {**candidate, "hypothesis": candidate.get("hypothesis") or "evidence identity check"}
    return check_factor_evidence_identity(outputs, lambda: compile_factor_candidate(compile_payload))
