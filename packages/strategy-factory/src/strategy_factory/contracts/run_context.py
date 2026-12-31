"""Task-local provenance for strategy status events."""

from contextlib import contextmanager
from contextvars import ContextVar

_active_run: ContextVar[str | None] = ContextVar("factory_run_id", default=None)


@contextmanager
def factory_run_scope(run_id: str):
    if not isinstance(run_id, str) or not run_id.strip() or run_id != run_id.strip():
        raise ValueError("invalid_factory_run_id")
    token = _active_run.set(run_id)
    try:
        yield
    finally:
        _active_run.reset(token)


def status_metadata(metadata):
    result = dict(metadata) if isinstance(metadata, dict) else {}
    current = _active_run.get()
    if current is not None:
        if result.get("factory_run_id", current) != current:
            raise ValueError("factory_run_id_conflict")
        result["factory_run_id"] = current
    return result
