"""One durable primary marker per run, through paper follow-up and final persistence."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import datetime
import logging
from typing import Any

from .persistence import persist_run_status_marker

logger = logging.getLogger(__name__)


class PrimaryRun:
    def __init__(self, db: Any, now: Callable[[], datetime]):
        self.db = db
        self.now = now
        self.marker: dict[str, Any] | None = None
        self.saving = False
        self.write_error: str | None = None

    async def __aenter__(self) -> PrimaryRun:
        return self

    async def begin(self, context: Any) -> None:
        if context.read_only:
            return
        if self.marker is not None:
            raise RuntimeError("a primary run already owns this marker")
        self.marker = {
            "run_id": context.run_id,
            "started_at": context.start,
            "execution_mode": context.execution_mode,
            "engine_version": context.engine_version,
            "trace_id": context.trace_id,
            "parity_role": context.parity_role,
            "read_only": False,
        }
        await persist_run_status_marker(self.db, **self.marker, status="running", reason="cycle_started")

    def saved(self, failures: list[dict[str, Any]]) -> None:
        # persist_run_result reports an unacknowledged write in the run audit.
        for failure in failures:
            if failure.get("operation") == "save_strategy_factory_run":
                self.write_error = failure.get("error") or "save_strategy_factory_run failed"
                return
        self.marker = None

    async def _terminate(self, marker: dict[str, Any], exc: BaseException) -> None:
        if self.saving:
            # A cancelled save can have committed already. Do not replace that
            # terminal summary (including evidence and audit) with a marker.
            get_run = getattr(self.db, "get_strategy_factory_run", None)
            if callable(get_run):
                try:
                    row = await get_run(marker["run_id"])
                    if isinstance(row, Mapping) and row.get("status") not in {None, "running"}:
                        return
                except Exception as read_error:
                    logger.warning("Could not verify primary run %s: %s", marker["run_id"], read_error)
        cancelled = isinstance(exc, asyncio.CancelledError)
        timed_out = isinstance(exc, TimeoutError)
        completed = self.now()
        await persist_run_status_marker(
            self.db,
            **marker,
            status="interrupted" if cancelled or timed_out else "failed",
            completed_at=completed,
            elapsed_seconds=round((completed - marker["started_at"]).total_seconds(), 1),
            error="StrategyFactory run_once cancelled before completion" if cancelled else str(exc),
            reason="cancelled" if cancelled else "timeout" if timed_out else type(exc).__name__,
        )

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self.marker is None or (exc is None and self.write_error is None):
            return
        # Repeated cancellation during shutdown must not detach a writer that
        # still owns the database. Propagate it once recovery has finished.
        cleanup = asyncio.create_task(
            self._terminate(self.marker, exc or RuntimeError(self.write_error)),
            name="strategy-factory-terminal-marker",
        )
        interrupted = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                interrupted = True
        cleanup.result()
        if interrupted:
            raise asyncio.CancelledError
