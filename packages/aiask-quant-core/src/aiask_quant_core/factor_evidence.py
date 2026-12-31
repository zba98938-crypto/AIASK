"""Bind mined factor history to its formula and evaluation contract, not its label."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from aiask_quant_core.factor_expression import (
    compile_factor_expression,
    dump_factor_expression,
    factor_formula as _formula,
)

VERSION = "factor_evidence.v2"
KEY_PREFIX = "factor_evidence:v2:"
RETURN_CONVENTION = "verified_exchange_sessions_exact_close"


# 默认严苛阈值 (生产标准)
STRICT_FACTOR_THRESHOLDS: dict[str, float] = {
    "min_sample_dates": 60.0,
    "min_avg_cross_section_n": 80.0,
    "min_ic_history_rows": 60.0,
    "min_abs_rank_ic_mean": 0.025,
    "min_rank_ic_ir": 0.25,
    "min_positive_ratio": 0.52,
}

def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def build_factor_evidence_identity(compiled: dict[str, Any], *, codes: list[str],
                                  horizon_days: int, lookback_bars: int,
                                  max_dates: int, min_cross_section: int) -> dict[str, Any]:
    contract = {
        "version": VERSION,
        "formula": _formula(compiled),
        "evaluation": {
            "return_convention": RETURN_CONVENTION,
            "horizon_days": int(horizon_days), "lookback_bars": int(lookback_bars),
            "max_dates": max(20, int(max_dates)), "min_cross_section": max(3, int(min_cross_section or 3)),
            "codes": sorted(set(str(code).strip() for code in codes if str(code).strip())),
        },
    }
    digest = _digest(contract)
    return {"status": "bound", "contract": contract, "sha256": digest, "factor_key": KEY_PREFIX + digest}


def check_factor_evidence_identity(outputs: dict, compile_formula) -> dict:
    """Validate the entire measurement contract and executable formula together."""
    identity = outputs.get("evidence_identity") or {}
    if not identity:
        return {"status": "unknown_legacy", "reason": "factor_evidence_identity_missing"}
    if not isinstance(identity, dict) or not isinstance(identity.get("contract"), dict):
        return {"status": "invalid", "reason": "factor_evidence_identity_invalid"}
    contract = identity["contract"]
    digest = _digest(contract)
    if (contract.get("version") == "factor_evidence.v1" and identity.get("status") == "bound"
            and identity.get("sha256") == digest
            and identity.get("factor_key") == outputs.get("factor_key") == "factor_evidence:v1:" + digest):
        return {"status": "unknown_legacy", "reason": "factor_evidence_calendar_revalidation_required"}
    if (contract.get("version") != VERSION or identity.get("status") != "bound"
            or identity.get("sha256") != digest or identity.get("factor_key") != KEY_PREFIX + digest
            or outputs.get("factor_key") != KEY_PREFIX + digest):
        return {"status": "invalid", "reason": "factor_evidence_identity_invalid"}
    try:
        compiled = compile_formula()
        formula = _formula(compiled)
        if contract.get("formula") != formula:
            # Recompute the exact prior spelling. The original digest, fields,
            # rank semantics and evaluation contract remain mandatory.
            candidate = compiled.get("candidate")
            if not candidate:
                return {"status": "mismatched", "reason": "factor_evidence_formula_mismatch"}
            checked = compile_factor_expression(candidate)
            legacy = dump_factor_expression(checked["compiled_code"], legacy=True)
            if _formula(checked) != formula or contract.get("formula") != dict(formula, expression_ast=legacy):
                return {"status": "mismatched", "reason": "factor_evidence_formula_mismatch"}
        evaluation = dict(contract.get("evaluation") or {})
        period = int(evaluation["horizon_days"])
        if (evaluation.get("return_convention") != RETURN_CONVENTION
                or period <= 0 or not evaluation.get("codes")
                or int(evaluation["lookback_bars"]) <= 0
                or int(evaluation["max_dates"]) < 20
                or int(evaluation["min_cross_section"]) < 3):
            raise ValueError("invalid evaluation")
    except (TypeError, ValueError, KeyError, SyntaxError):
        return {"status": "invalid", "reason": "factor_evidence_identity_invalid"}
    return {**identity, "period": str(period), "reason": None}
