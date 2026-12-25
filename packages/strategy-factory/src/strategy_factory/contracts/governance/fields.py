"""治理契约版本、候选字段取值和可追溯标识。"""
from __future__ import annotations

from dataclasses import field
from typing import Any


GOVERNANCE_PLANE_CONTRACT_VERSION = "strategy_factory.governance_plane.v1"
GATE_ARTIFACT_CONTRACT_VERSION = "strategy_factory.gate_artifact.v1"
GOVERNANCE_PLANE_V2_CONTRACT_VERSION = "strategy_factory.governance_plane.v2"
GATE_ARTIFACT_V2_CONTRACT_VERSION = "strategy_factory.gate_artifact.v2"
PREDICTION_TRACE_CONTRACT_VERSION = "strategy_factory.prediction_trace.v2"
PREDICTION_TRACE_LEDGER_CONTRACT_VERSION = "strategy_factory.prediction_trace_ledger.v2"
DEDUP_ARTIFACT_CONTRACT_VERSION = "strategy_factory.dedup_artifact.v1"
SUBMISSION_ARTIFACT_CONTRACT_VERSION = "strategy_factory.submission_artifact.v1"
GOVERNANCE_EVIDENCE_ARTIFACT_CONTRACT_VERSION = "strategy_factory.governance_evidence_artifact.v1"


def _string(value: Any) -> str:
    return str(value or "").strip()


def _normalized_text(value: Any) -> str:
    return _string(value).lower()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except Exception:
        return int(default)


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return float(default)


def _confidence_contract_status(confidence_contract: dict[str, Any]) -> str | None:
    contract = dict(confidence_contract or {})
    if not contract:
        return None
    prediction_quality = dict(
        contract.get("prediction_quality")
        or contract.get("probability_quality")
        or {}
    )
    support_samples = _safe_int(
        prediction_quality.get("support_samples")
        or prediction_quality.get("sample_size")
        or contract.get("support_samples")
        or contract.get("sample_size"),
        0,
    )
    contract_version = _normalized_text(
        prediction_quality.get("contract_version")
        or contract.get("contract_version")
        or prediction_quality.get("version")
        or contract.get("version")
    )
    explicit_stable = prediction_quality.get("contract_version_stable")
    if explicit_stable is None:
        explicit_stable = contract.get("contract_version_stable")
    version_stable = (
        bool(explicit_stable)
        if explicit_stable is not None
        else bool(contract_version)
        and not any(token in contract_version for token in ("draft", "unstable", "experimental", "preview", "beta", "alpha"))
    )
    if support_samples < 50:
        return "insufficient"
    if support_samples < 100:
        return "diagnostic_ready"
    return "comparable_ready" if version_stable else "diagnostic_ready"


def _compact_list(values: Any, *, limit: int = 8) -> list[str]:
    items: list[str] = []
    for value in list(values or []):
        token = _string(value)
        if token and token not in items:
            items.append(token)
        if len(items) >= limit:
            break
    return items


def _compact_mapping(
    value: Any,
    *,
    allowed_keys: tuple[str, ...] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    payload = dict(value or {})
    if not payload:
        return {}
    items = (
        [(key, payload.get(key)) for key in allowed_keys]
        if allowed_keys is not None
        else list(payload.items())
    )
    result: dict[str, Any] = {}
    for key, raw in items:
        if raw in (None, "", [], {}):
            continue
        result[key] = raw
        if limit is not None and len(result) >= limit:
            break
    return result


def _candidate_payload_value(candidate: dict[str, Any], key: str, default: Any = None) -> Any:
    payload = dict(candidate or {})
    if key in payload and payload.get(key) is not None:
        return payload.get(key)
    params = dict(payload.get("params") or {})
    if key in params and params.get(key) is not None:
        return params.get(key)
    return default


def _candidate_prediction_trace_id(candidate: dict[str, Any]) -> str:
    payload = dict(candidate or {})
    return _string(
        payload.get("prediction_trace_id")
        or payload.get("trace_id")
        or _candidate_payload_value(payload, "prediction_trace_id")
        or _candidate_payload_value(payload, "trace_id")
    )


def _candidate_trace_ids(candidate: dict[str, Any]) -> list[str]:
    trace_id = _candidate_prediction_trace_id(candidate)
    return [trace_id] if trace_id else []


def _candidate_research_protocol_version(candidate: dict[str, Any]) -> str:
    payload = dict(candidate or {})
    contract = dict(
        payload.get("research_validation_contract")
        or _candidate_payload_value(payload, "research_validation_contract")
        or {}
    )
    return _string(
        payload.get("research_protocol_version")
        or _candidate_payload_value(payload, "research_protocol_version")
        or contract.get("contract_version")
    )


def _candidate_contract_version(candidate: dict[str, Any]) -> str:
    payload = dict(candidate or {})
    return _string(
        payload.get("candidate_contract_version")
        or _candidate_payload_value(payload, "candidate_contract_version")
    )


def _candidate_spec_completeness(candidate: dict[str, Any]) -> str:
    payload = dict(candidate or {})
    contract = dict(
        payload.get("research_validation_contract")
        or _candidate_payload_value(payload, "research_validation_contract")
        or {}
    )
    return _string(
        payload.get("spec_completeness")
        or _candidate_payload_value(payload, "spec_completeness")
        or contract.get("spec_completeness")
    )


def _candidate_field_provenance_summary(candidate: dict[str, Any]) -> dict[str, Any]:
    payload = dict(candidate or {})
    contract = dict(
        payload.get("research_validation_contract")
        or _candidate_payload_value(payload, "research_validation_contract")
        or {}
    )
    return _compact_mapping(
        payload.get("field_provenance_summary")
        or _candidate_payload_value(payload, "field_provenance_summary")
        or contract.get("field_provenance_summary")
        or {},
    )


def _candidate_artifact_ids(candidate: dict[str, Any]) -> list[str]:
    payload = dict(candidate or {})
    params = dict(payload.get("params") or {})
    candidate_provenance = dict(payload.get("candidate_provenance") or params.get("candidate_provenance") or {})
    return _compact_list(
        [
            payload.get("strategy_id"),
            payload.get("id"),
            payload.get("source_candidate_artifact_id"),
            payload.get("source_generation_artifact_id"),
            payload.get("source_validation_artifact_id"),
            payload.get("candidate_memory_record_id"),
            payload.get("hypothesis_artifact_id"),
            payload.get("multiple_testing_registry_record_id"),
            payload.get("vector_profile_id"),
            payload.get("paper_account_id"),
            payload.get("incubation_account_id"),
            payload.get("promotion_review_id"),
            candidate_provenance.get("source_candidate_artifact_id"),
            candidate_provenance.get("source_generation_artifact_id"),
            candidate_provenance.get("source_validation_artifact_id"),
            candidate_provenance.get("memory_record_id"),
            params.get("source_candidate_artifact_id"),
            params.get("source_generation_artifact_id"),
            params.get("source_validation_artifact_id"),
            params.get("candidate_memory_record_id"),
            params.get("multiple_testing_registry_record_id"),
            params.get("vector_profile_id"),
        ],
        limit=16,
    )


def _candidate_retrieval_context_ids(candidate: dict[str, Any]) -> list[str]:
    payload = dict(candidate or {})
    params = dict(payload.get("params") or {})
    candidate_provenance = dict(payload.get("candidate_provenance") or params.get("candidate_provenance") or {})
    research_task = dict(payload.get("research_task") or params.get("research_task") or {})
    return _compact_list(
        [
            research_task.get("task_id"),
            research_task.get("event_id"),
            payload.get("task_run_id"),
            payload.get("multiple_testing_registry_record_id"),
            payload.get("candidate_memory_record_id"),
            payload.get("vector_profile_id"),
            candidate_provenance.get("memory_record_id"),
            params.get("task_run_id"),
            params.get("multiple_testing_registry_record_id"),
            params.get("candidate_memory_record_id"),
            params.get("vector_profile_id"),
        ],
        limit=16,
    )


def _normalize_hard_failure_entry(
    reason_code: Any,
    *,
    issue: str,
    field: Any = None,
    detail: Any = None,
) -> dict[str, Any] | None:
    code = _string(reason_code)
    field_name = _string(field)
    if not code:
        return None
    payload = {
        "reason_code": code,
        "issue": issue,
        "severity": "reject",
        "decision": "reject",
    }
    if field_name:
        payload["field"] = field_name
    if _string(detail):
        payload["detail"] = _string(detail)
    return payload


def _unique_hard_failures(entries: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in list(entries or []):
        payload = dict(item or {})
        reason_code = _string(payload.get("reason_code"))
        field_name = _string(payload.get("field"))
        if not reason_code:
            continue
        dedupe_key = (field_name, reason_code)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        unique.append(payload)
    return unique
