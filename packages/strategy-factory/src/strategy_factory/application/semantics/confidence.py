"""概率、区间及校准质量口径。"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from .audit import _normalize_claims, _normalize_evidences
from .fields import (
    _CONFIDENCE_CONTRACT_VERSION,
    _as_dict,
    _candidate_value,
    _first_non_empty,
    _safe_float,
    _safe_int,
    _string,
)


def _quality_band(
    *,
    support_samples: int,
    brier_score: Optional[float],
    ece: Optional[float],
) -> str:
    if support_samples <= 0 and brier_score is None and ece is None:
        return "unknown"
    score = 0
    if support_samples >= 100:
        score += 2
    elif support_samples >= 50:
        score += 1
    if brier_score is not None:
        if brier_score <= 0.10:
            score += 2
        elif brier_score <= 0.20:
            score += 1
    if ece is not None:
        if ece <= 0.04:
            score += 2
        elif ece <= 0.08:
            score += 1
    if score >= 5:
        return "good"
    if score >= 3:
        return "fair"
    if score >= 1:
        return "medium"
    return "unknown"


def _collect_probability_payloads(candidate: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    payload = dict(candidate or {})
    evidence_chain = _as_dict(_candidate_value(payload, "evidence_chain"))
    prediction_contract = _as_dict(_candidate_value(payload, "prediction_contract"))
    confidence_contract = _as_dict(_candidate_value(payload, "confidence_contract"))
    prediction_quality = _as_dict(
        confidence_contract.get("prediction_quality")
        or confidence_contract.get("probability_quality")
    )
    prediction_interval = _as_dict(confidence_contract.get("prediction_interval"))
    claims = _normalize_claims(prediction_contract)
    evidences = _normalize_evidences(evidence_chain)
    raw_probs: list[float] = []
    calibrated_probs: list[float] = []
    support_samples: list[int] = []
    ece = _safe_float(
        _first_non_empty(
            prediction_quality.get("ece"),
            confidence_contract.get("ece"),
        )
    )
    brier_score = _safe_float(
        _first_non_empty(
            prediction_quality.get("brier_score"),
            confidence_contract.get("brier_score"),
        )
    )
    calibration_gap = _safe_float(
        _first_non_empty(
            prediction_quality.get("calibration_gap"),
            confidence_contract.get("calibration_gap"),
        )
    )

    def _append_probability(
        raw_value: Any,
        calibrated_value: Any,
        sample_size_value: Any,
    ) -> None:
        raw = _safe_float(raw_value)
        calibrated = _safe_float(calibrated_value)
        sample_size = _safe_int(sample_size_value)
        if raw is not None:
            raw_probs.append(raw)
        if calibrated is not None:
            calibrated_probs.append(calibrated)
        if sample_size > 0:
            support_samples.append(sample_size)

    _append_probability(
        _first_non_empty(
            prediction_quality.get("raw_probability"),
            confidence_contract.get("raw_probability"),
            confidence_contract.get("probability"),
        ),
        _first_non_empty(
            prediction_quality.get("calibrated_probability"),
            confidence_contract.get("calibrated_probability"),
        ),
        _first_non_empty(
            prediction_quality.get("support_samples"),
            prediction_quality.get("sample_size"),
            confidence_contract.get("support_samples"),
            confidence_contract.get("sample_size"),
        ),
    )

    for claim in claims:
        _append_probability(
            _first_non_empty(
                claim.get("raw_probability"),
                claim.get("probability"),
                claim.get("confidence"),
                claim.get("expected_probability"),
            ),
            _first_non_empty(
                claim.get("calibrated_probability"),
                claim.get("calibrated_confidence"),
            ),
            _first_non_empty(
                claim.get("support_samples"),
                claim.get("sample_size"),
            ),
        )

    for evidence in evidences:
        _append_probability(
            _first_non_empty(
                evidence.get("raw_confidence"),
                evidence.get("raw_probability"),
                evidence.get("confidence"),
            ),
            _first_non_empty(
                evidence.get("calibrated_confidence"),
                evidence.get("calibrated_probability"),
            ),
            _first_non_empty(
                evidence.get("support_samples"),
                evidence.get("sample_size"),
            ),
        )

    return {
        "existing_contract": confidence_contract,
        "prediction_quality": prediction_quality,
        "prediction_interval": prediction_interval,
        "claims": claims,
        "evidences": evidences,
        "raw_probs": raw_probs,
        "calibrated_probs": calibrated_probs,
        "support_samples": support_samples,
        "ece": ece,
        "brier_score": brier_score,
        "calibration_gap": calibration_gap,
    }

def synthesize_confidence_contract(
    candidate: Optional[Mapping[str, Any]],
    *,
    signal_quality: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    payload = dict(candidate or {})
    collected = _collect_probability_payloads(payload)
    existing_contract = dict(collected.get("existing_contract") or {})
    prediction_quality_payload = dict(collected.get("prediction_quality") or {})
    prediction_interval_payload = dict(collected.get("prediction_interval") or {})
    raw_probs = list(collected.get("raw_probs") or [])
    calibrated_probs = list(collected.get("calibrated_probs") or [])
    support_samples = max(
        [0, *[int(value) for value in list(collected.get("support_samples") or []) if int(value) > 0]],
        default=0,
    )
    if support_samples <= 0:
        support_samples = _safe_int(dict(signal_quality or {}).get("primary_effective_n"), 0)

    raw_probability = (
        round(sum(raw_probs) / len(raw_probs), 6)
        if raw_probs
        else _safe_float(
            _first_non_empty(
                prediction_quality_payload.get("raw_probability"),
                existing_contract.get("raw_probability"),
                existing_contract.get("probability"),
            )
        )
    )
    calibrated_probability = (
        round(sum(calibrated_probs) / len(calibrated_probs), 6)
        if calibrated_probs
        else _safe_float(
            _first_non_empty(
                prediction_quality_payload.get("calibrated_probability"),
                existing_contract.get("calibrated_probability"),
            )
        )
    )
    calibration_method = _string(
        _first_non_empty(
            prediction_quality_payload.get("calibration_method"),
            existing_contract.get("calibration_method"),
        )
    ) or ("none" if calibrated_probability is None else "system_blend")
    ece = _safe_float(collected.get("ece"))
    brier_score = _safe_float(collected.get("brier_score"))
    calibration_gap = _safe_float(collected.get("calibration_gap"))
    quality = _string(
        _first_non_empty(
            prediction_quality_payload.get("quality"),
            existing_contract.get("quality"),
        )
    ).lower() or _quality_band(
        support_samples=support_samples,
        brier_score=brier_score,
        ece=ece,
    )
    lower = _safe_float(
        _first_non_empty(
            prediction_interval_payload.get("lower"),
            existing_contract.get("lower"),
        )
    )
    upper = _safe_float(
        _first_non_empty(
            prediction_interval_payload.get("upper"),
            existing_contract.get("upper"),
        )
    )
    coverage_target = _safe_float(
        _first_non_empty(
            prediction_interval_payload.get("coverage_target"),
            existing_contract.get("coverage_target"),
        )
    )
    observed_coverage = _safe_float(
        _first_non_empty(
            prediction_interval_payload.get("observed_coverage"),
            existing_contract.get("observed_coverage"),
        )
    )
    coverage_proxy = _safe_float(
        _first_non_empty(
            prediction_interval_payload.get("coverage_proxy"),
            existing_contract.get("coverage_proxy"),
        )
    )
    coverage_gap = _safe_float(
        _first_non_empty(
            prediction_interval_payload.get("coverage_gap"),
            existing_contract.get("coverage_gap"),
        )
    )
    interval_method = _string(
        _first_non_empty(
            prediction_interval_payload.get("method"),
            existing_contract.get("prediction_interval_method"),
            existing_contract.get("interval_method"),
        )
    ) or "system_blend"

    warnings = [
        _string(item)
        for item in list(existing_contract.get("warnings") or [])
        if _string(item)
    ]
    if support_samples <= 0:
        warnings.append("缺少稳定 support_samples，confidence_contract 仅作诊断用途")
    if calibrated_probability is None:
        warnings.append("缺少 calibrated_probability，当前以原始置信度近似")
    if calibration_method in {"none", "raw"}:
        warnings.append("概率未经显式校准，可能存在系统性偏差")
    warnings = list(dict.fromkeys(warnings))

    return {
        "contract_version": _CONFIDENCE_CONTRACT_VERSION,
        "producer": "system",
        "prediction_quality": {
            "raw_probability": raw_probability,
            "calibrated_probability": calibrated_probability,
            "support_samples": support_samples,
            "calibration_method": calibration_method,
            "ece": ece,
            "brier_score": brier_score,
            "calibration_gap": calibration_gap,
            "quality": quality,
            "contract_version": _CONFIDENCE_CONTRACT_VERSION,
            "contract_version_stable": True,
        },
        "prediction_interval": {
            "lower": lower,
            "upper": upper,
            "coverage_target": coverage_target,
            "observed_coverage": observed_coverage,
            "coverage_proxy": coverage_proxy,
            "coverage_gap": coverage_gap,
            "method": interval_method,
        },
        "warnings": warnings,
        "source_inputs": {
            "llm": existing_contract,
            "prediction_contract": {
                "claim_count": len(list(collected.get("claims") or [])),
            },
            "evidence_chain": {
                "evidence_count": len(list(collected.get("evidences") or [])),
            },
            "signal_quality": {
                "primary_effective_n": _safe_int(dict(signal_quality or {}).get("primary_effective_n"), 0),
            },
        },
    }
