"""Immutable per-adapter service context and host lifecycle registration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, fields, replace
from threading import RLock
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


@dataclass(frozen=True, slots=True)
class _Bindings:
    context: StorageContext = StorageContext()
    cleanup: tuple[CleanupCallback, ...] = ()

    def overlay(self, additions: _Bindings) -> _Bindings:
        changes = {
            field.name: value
            for field in fields(additions.context)
            if (value := getattr(additions.context, field.name)) is not None
        }
        callbacks = list(self.cleanup)
        for callback in additions.cleanup:
            if callback not in callbacks:
                callbacks.append(callback)
        return _Bindings(replace(self.context, **changes), tuple(callbacks))


_lock = RLock()
_independent = _Bindings()
_published = _Bindings()
_pending: ContextVar[_Bindings | None] = ContextVar("pending_storage_hooks", default=None)


@contextmanager
def stage_storage_runtime_hooks() -> Iterator[None]:
    """Replace host defaults only on success, after any enclosing validation.

    Registrations outside host configuration survive a switch. Previously
    published callbacks may still own live clients, even after a switch.
    """
    global _published
    parent = _pending.get()
    token = _pending.set(parent or _Bindings())
    try:
        yield
        additions = _pending.get()
        assert additions is not None
    finally:
        _pending.reset(token)
    if parent is not None:
        _pending.set(additions)
        return
    with _lock:
        base = _Bindings(_independent.context, _published.cleanup)
        _published = base.overlay(additions)


def default_storage_context() -> StorageContext:
    return _published.context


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
    global _independent, _published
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
    additions = _Bindings(supplied, tuple(cleanup_callbacks or ()))
    pending = _pending.get()
    if pending is not None:
        _pending.set(pending.overlay(additions))
        return
    with _lock:
        _independent = _independent.overlay(additions)
        _published = _published.overlay(additions)


def clear_storage_runtime_hooks() -> None:
    global _independent, _published
    if _pending.get() is not None:
        _pending.set(_Bindings())
        return
    with _lock:
        _independent = _published = _Bindings()


def get_text_embedding_service_factory() -> Callable[[], TextEmbeddingService] | None:
    """Host readiness probe."""
    return default_storage_context().text_embedding_service_factory


def iter_cleanup_callbacks() -> tuple[CleanupCallback, ...]:
    return _published.cleanup
