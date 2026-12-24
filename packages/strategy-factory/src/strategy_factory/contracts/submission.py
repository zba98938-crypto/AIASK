"""In-process records for candidate evaluation, admission and durable outcomes.

No status or identity is recomputed when crossing a boundary. The existing
candidate contract and admission decision are carried through in full.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True, kw_only=True)
class SubmissionExecutionOptions:
    read_only: bool = False
    source: str = "strategy_factory_submit"
    record_only: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class SubmissionContext:
    strategy_id: str
    name: str
    candidate: dict[str, Any]
    snapshot: dict[str, Any]
    data: dict[str, Any]
    metrics: dict[str, Any]
    existing: dict[str, Any] | None
    semantic_audit: dict[str, Any]
    gate_a_override: dict[str, Any] | None
    options: SubmissionExecutionOptions

    @property
    def refresh_existing(self) -> bool:
        return self.existing is not None

    @property
    def existing_status(self) -> str:
        return str((self.existing or {}).get("status") or "draft")


@dataclass(frozen=True, slots=True, kw_only=True)
class SubmissionDecision:
    candidate: dict[str, Any]
    data: dict[str, Any]
    gate: dict[str, Any]
    validation_report: dict[str, Any] | None
    risk_report: dict[str, Any] | None
    action: dict[str, Any]
    lane: str
    final_status: str
    provenance: dict[str, Any]
    budget: dict[str, Any]
    budget_track: str
    quality_report: dict[str, Any]


@dataclass(frozen=True, slots=True, kw_only=True)
class SubmissionOutcome:
    post_gate: dict[str, Any]
    multiple_testing_registry: dict[str, Any]
    registry_record_id: Any
    factor_performance: dict[str, Any]
