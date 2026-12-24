"""Immutable per-adapter service context and host lifecycle registration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields, replace
from typing import Any, Protocol


class SignalEvidenceBuilder(Protocol):
    def __call__(
        self, strategy: dict[str, Any], *, signal_id: str, position_id: str | None,
        account_id: str | None, signal_date: Any, code: str | None,
    ) -> list[dict[str, Any]]: ...


class ExecutionAuditSnapshotBuilder(Protocol):
    def __call__(
        self, *, strategy_id: str, verification: dict, acceptance: dict, audit_summary: dict,
        verdict_status: str, verdict_reasons: list[str], execution_hard_gate_passed: bool,
        as_of: str, correlation_id: str, source_action: str, metadata: dict,
        factory_run_id: str | None = None, trace_id: str | None = None,
        submission_lane: str | None = None, parent_task_run_id: str | None = None,
    ) -> dict[str, Any]: ...


class ExecutionAuditSnapshotMetadata(Protocol):
    def __call__(self, payload: dict, *, snapshot: dict) -> dict[str, Any]: ...


class ExecutionGate(Protocol):
    def __call__(
        self, audit_summary: dict[str, Any], *, strategy_type: str | None,
    ) -> tuple[str, list[str], dict[str, bool], dict[str, float | int | None]]: ...


class EventExtractor(Protocol):
    def __call__(self, items: list[dict], *, top_n: int) -> dict[str, Any]: ...


class RejectedKlineRecorder(Protocol):
    def __call__(self, *, stock_code: str, rejected_rows: list[dict], source: str) -> Any: ...


class TextEmbeddingService(Protocol):
    def is_enabled(self) -> bool: ...

    async def embed_text(self, text: str) -> list[float]: ...


CleanupCallback = Callable[[], Awaitable[Any] | Any]


@dataclass(frozen=True, slots=True)
class StorageContext:
    """Optional application services captured when a host constructs an adapter."""

    signal_evidence_builder: SignalEvidenceBuilder | None = None
    execution_audit_snapshot_builder: ExecutionAuditSnapshotBuilder | None = None
    execution_audit_snapshot_metadata: ExecutionAuditSnapshotMetadata | None = None
    execution_audit_gate_evaluator: ExecutionGate | None = None
    event_extractor: EventExtractor | None = None
    headline_sentiment_classifier: Callable[[str], str] | None = None
    text_embedding_service_factory: Callable[[], TextEmbeddingService] | None = None
    rejected_kline_recorder: RejectedKlineRecorder | None = None


_default_context = StorageContext()
_cleanup_callbacks: list[CleanupCallback] = []


def default_storage_context() -> StorageContext:
    return _default_context


def configure_storage_runtime_hooks(
    *,
    signal_evidence_builder: SignalEvidenceBuilder | None = None,
    execution_audit_snapshot_builder: ExecutionAuditSnapshotBuilder | None = None,
    execution_audit_snapshot_metadata: ExecutionAuditSnapshotMetadata | None = None,
    event_extractor: EventExtractor | None = None,
    headline_sentiment_classifier: Callable[[str], str] | None = None,
    text_embedding_service_factory: Callable[[], TextEmbeddingService] | None = None,
    rejected_kline_recorder: RejectedKlineRecorder | None = None,
    execution_audit_gate_evaluator: ExecutionGate | None = None,
    cleanup_callbacks: list[CleanupCallback] | tuple[CleanupCallback, ...] | None = None,
) -> None:
    """Compatibility bootstrap for new adapters. Existing snapshots are immutable."""
    global _default_context
    supplied = StorageContext(
        signal_evidence_builder=signal_evidence_builder,
        execution_audit_snapshot_builder=execution_audit_snapshot_builder,
        execution_audit_snapshot_metadata=execution_audit_snapshot_metadata,
        execution_audit_gate_evaluator=execution_audit_gate_evaluator,
        event_extractor=event_extractor,
        headline_sentiment_classifier=headline_sentiment_classifier,
        text_embedding_service_factory=text_embedding_service_factory,
        rejected_kline_recorder=rejected_kline_recorder,
    )
    changes = {
        field.name: value
        for field in fields(supplied)
        if (value := getattr(supplied, field.name)) is not None
    }
    _default_context = replace(_default_context, **changes)
    for callback in cleanup_callbacks or ():
        if callback not in _cleanup_callbacks:
            _cleanup_callbacks.append(callback)


def clear_storage_runtime_hooks() -> None:
    global _default_context
    _default_context = StorageContext()
    _cleanup_callbacks.clear()


def get_text_embedding_service_factory() -> Callable[[], TextEmbeddingService] | None:
    """Host readiness probe."""
    return _default_context.text_embedding_service_factory


def iter_cleanup_callbacks() -> tuple[CleanupCallback, ...]:
    return tuple(_cleanup_callbacks)
