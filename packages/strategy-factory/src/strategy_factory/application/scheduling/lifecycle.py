"""One durable primary marker per run, through paper follow-up and final persistence."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import datetime
import logging
from typing import Any

from .persistence import persist_run_status_marker
from .receipts import has_negative_flag

logger = logging.getLogger(__name__)


class PrimaryRun:
    def __init__(self, db: Any, now: Callable[[], datetime]):
        self.db = db
        self.now = now
        self.marker: dict[str, Any] | None = None
        self.saving = False
        self.write_error: str | None = None
        self.run_id: str | None = None
        self.durable_status: str | None = None
        self.acknowledged = False
        self.marker_error: str | None = None
        self.finished = asyncio.Event()

    @property
    def diagnostics(self) -> dict[str, Any]:
        if not self.run_id:
            return {}
        return {
            "run_write_acknowledged": self.acknowledged,
            "durable_run_status": self.durable_status,
            **({"terminal_marker_error": self.marker_error} if self.marker_error else {}),
            **({"run_write_error": self.write_error} if self.write_error else {}),
        }

    async def __aenter__(self) -> PrimaryRun:
        return self

    async def begin(self, context: Any) -> None:
        if context.read_only:
            return
        if self.marker is not None:
            raise RuntimeError("a primary run already owns this marker")
        self.run_id = context.run_id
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

    def saved(self, failures: list[dict[str, Any]], results: dict[str, Any]) -> None:
        # persist_run_result reports an unacknowledged write in the run audit.
        for failure in failures:
            if failure.get("operation") == "save_strategy_factory_run":
                self.write_error = failure.get("error") or "save_strategy_factory_run failed"
                return
        if hasattr(self.db, "save_strategy_factory_run"):
            self.acknowledged = True
            self.durable_status = results.get("status")
        self.marker = None

    async def reconcile(self, results: dict[str, Any]) -> None:
        """Resolve a failed final save before publishing the result or closing the task lease."""
        if self.write_error is None:
            return
        await self._recover(RuntimeError(self.write_error))
        results["status"] = self.durable_status or "failed"
        results["summary"].update(self.diagnostics)
        if "pipeline" in results:
            results["pipeline"]["status"] = results["status"]

    async def _terminate(self, marker: dict[str, Any], exc: BaseException) -> None:
        if self.saving:
            # A cancelled save can have committed already. Do not replace that
            # terminal summary (including evidence and audit) with a marker.
            get_run = getattr(self.db, "get_strategy_factory_run", None)
            if not callable(get_run):
                raise RuntimeError("primary run readback unavailable")
            row = await get_run(marker["run_id"])
            if (
                not isinstance(row, Mapping)
                or row.get("run_id") != marker["run_id"]
                or has_negative_flag(row)
                or not row.get("status")
                or row.get("status") == "error"
            ):
                raise RuntimeError("primary run readback unavailable")
            if row["status"] != "running":
                self.durable_status = row["status"]
                return
        cancelled = isinstance(exc, asyncio.CancelledError)
        timed_out = isinstance(exc, TimeoutError)
        completed = self.now()
        terminal = "interrupted" if cancelled or timed_out else "failed"
        await persist_run_status_marker(
            self.db,
            **marker,
            status=terminal,
            completed_at=completed,
            elapsed_seconds=round((completed - marker["started_at"]).total_seconds(), 1),
            error="StrategyFactory run_once cancelled before completion" if cancelled else str(exc),
            reason="cancelled" if cancelled else "timeout" if timed_out else type(exc).__name__,
        )

        if hasattr(self.db, "save_strategy_factory_run"):
            self.durable_status = terminal

    async def __aexit__(self, exc_type, exc, tb) -> None:
        try:
            if exc is not None:
                await self._recover(exc)
        finally:
            self.finished.set()

    async def _recover(self, exc: BaseException) -> None:
        if self.marker is None:
            return
        marker, self.marker = self.marker, None
        # Repeated cancellation during shutdown must not detach a writer that
        # still owns the database. Propagate it once recovery has finished.
        cleanup = asyncio.create_task(
            self._terminate(marker, exc),
            name="strategy-factory-terminal-marker",
        )
        interrupted = False
        try:
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    interrupted = True
            cleanup.result()
        except Exception as marker_error:
            # Keep the initiating timeout or cancellation visible.
            self.marker_error = str(marker_error)
            logger.warning("Terminal run marker unconfirmed for %s: %s", self.run_id, marker_error)
        if interrupted:
            raise asyncio.CancelledError
