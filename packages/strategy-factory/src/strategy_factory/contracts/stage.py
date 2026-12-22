"""Stage and run status contracts shared by reports and scheduling."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class StageStatus(str, Enum):
    COMPLETED = "completed"
    PARTIAL = "partial"
    SKIPPED = "skipped"
    FAILED = "failed"


class FactoryRunStatus(str, Enum):
    SUCCESS = "success"
    SUCCESS_OBSERVE_ONLY = "success_observe_only"
    SUCCESS_NO_SUBMISSION = "success_no_submission"
    SUCCESS_NO_STRATEGY = "success_no_strategy"
    PARTIAL = "partial"  # legacy alias retained for read-path compatibility
    PARTIAL_INFRA = "partial_infra"
    PARTIAL_LLM = "partial_llm"
    SKIPPED = "skipped"
    FAILED = "failed"


_STAGE_STATUS_ALIASES = {
    "completed": StageStatus.COMPLETED,
    "complete": StageStatus.COMPLETED,
    "success": StageStatus.COMPLETED,
    "succeeded": StageStatus.COMPLETED,
    "done": StageStatus.COMPLETED,
    "partial": StageStatus.PARTIAL,
    "degraded": StageStatus.PARTIAL,
    "warning": StageStatus.PARTIAL,
    "warnings": StageStatus.PARTIAL,
    "skipped": StageStatus.SKIPPED,
    "disabled": StageStatus.SKIPPED,
    "noop": StageStatus.SKIPPED,
    "failed": StageStatus.FAILED,
    "error": StageStatus.FAILED,
}

_RUN_STATUS_ALIASES = {
    "success": FactoryRunStatus.SUCCESS,
    "success_observe_only": FactoryRunStatus.SUCCESS_OBSERVE_ONLY,
    "success_no_submission": FactoryRunStatus.SUCCESS_NO_SUBMISSION,
    "success_no_strategy": FactoryRunStatus.SUCCESS_NO_STRATEGY,
    "partial": FactoryRunStatus.PARTIAL,
    "partial_infra": FactoryRunStatus.PARTIAL_INFRA,
    "partial_llm": FactoryRunStatus.PARTIAL_LLM,
    "skipped": FactoryRunStatus.SKIPPED,
    "failed": FactoryRunStatus.FAILED,
}

# P2 (R6): priority ordering for status resolution. Higher index = higher
# priority; ties are broken by the natural order of detection (failed first,
# success last). When multiple conditions trigger we always return the
# highest-priority status. ``PARTIAL`` is a *legacy* status that the new
# resolver never emits — kept in the enum for read-path back-compat.
_FACTORY_RUN_STATUS_PRIORITY: tuple[FactoryRunStatus, ...] = (
    FactoryRunStatus.FAILED,
    FactoryRunStatus.SKIPPED,
    FactoryRunStatus.PARTIAL_INFRA,
    FactoryRunStatus.PARTIAL_LLM,
    FactoryRunStatus.SUCCESS_OBSERVE_ONLY,
    FactoryRunStatus.SUCCESS_NO_STRATEGY,
    FactoryRunStatus.SUCCESS_NO_SUBMISSION,
    FactoryRunStatus.SUCCESS,
)
STAGE_RESULT_CONTRACT_VERSION = 1


def normalize_stage_status(value: Any, default: StageStatus = StageStatus.COMPLETED) -> StageStatus:
    if isinstance(value, StageStatus):
        return value
    token = str(value or "").strip().lower()
    return _STAGE_STATUS_ALIASES.get(token, default)


def normalize_run_status(value: Any, default: FactoryRunStatus = FactoryRunStatus.FAILED) -> FactoryRunStatus:
    if isinstance(value, FactoryRunStatus):
        return value
    token = str(value or "").strip().lower()
    return _RUN_STATUS_ALIASES.get(token, default)


@dataclass(slots=True)
class StageResult:
    stage: str
    trace_id: str
    status: StageStatus
    ok: bool
    hard_failure: bool = False
    degraded: bool = False
    skip_reason: Optional[str] = None
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = dict(self.payload)
        raw_status = data.pop("status", None)
        data.pop("ok", None)
        data.pop("hard_failure", None)
        data.pop("degraded", None)
        data.pop("skip_reason", None)
        warnings = list(data.get("warnings") or [])
        blockers = list(data.get("blockers") or [])
        persistence_failures = list(data.get("persistence_failures") or [])
        result = {
            "stage": self.stage,
            "trace_id": self.trace_id,
            "stage_contract_version": STAGE_RESULT_CONTRACT_VERSION,
            "status": self.status.value,
            "ok": bool(self.ok),
            "hard_failure": bool(self.hard_failure),
            "degraded": bool(self.degraded),
            "warning_count": int(data.get("warning_count") or len(warnings)),
            "blocker_count": int(data.get("blocker_count") or len(blockers)),
            "persistence_failure_count": int(
                data.get("persistence_failure_count") or len(persistence_failures)
            ),
            **data,
        }
        if self.skip_reason:
            result["skip_reason"] = self.skip_reason
        if raw_status is not None and normalize_stage_status(raw_status) != self.status:
            result["raw_status"] = raw_status
        return result
