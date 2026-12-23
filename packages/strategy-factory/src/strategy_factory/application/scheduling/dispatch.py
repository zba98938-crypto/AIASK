"""Persist and drain ad-hoc factory requests under one bounded worker queue."""

from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from datetime import datetime
from typing import Any, Awaitable, Callable
from uuid import uuid4

from ...contracts.stage import normalize_run_status
from ..factory_execution import FactoryExecutionMode
from ..runtime import _call_optional_async
from .lifecycle import PrimaryRun
from .policy import DispatchLimits

logger = logging.getLogger(__name__)


class DispatchQueue:
    def __init__(self, limits: DispatchLimits, now: Callable[[], datetime]):
        self.limits = limits
        self.now = now
        self.tasks: dict[str, asyncio.Task] = {}
        self.running: dict[str, None] = {}
        self.latest_id: str | None = None
        self.closed = False
        self._shadows: dict[str, dict[str, Any]] = {}
        self._primaries: dict[str, PrimaryRun] = {}
        self._admission = asyncio.Lock()
        self._workers = asyncio.Semaphore(limits.capacity)

    def primary_run(self, db: Any, dispatch_id: str | None) -> PrimaryRun:
        """Track one lifecycle across the serial shield and its dispatch worker."""
        primary = PrimaryRun(db, self.now)
        if dispatch_id and dispatch_id in self.running:
            self._primaries[dispatch_id] = primary
        return primary

    def active_ids(self) -> list[str]:
        return [key for key, task in self.tasks.items() if not task.done()]

    async def close_admission(self) -> None:
        self.closed = True
        # An enqueue already persisting its "queued" row has to finish either
        # publishing or terminating it before the repository can be closed.
        async with self._admission:
            pass
        # New workers must enter their cleanup handlers before cancellation.
        await asyncio.sleep(0)
        for key, task in list(self.tasks.items()):
            if key not in self.running and not task.done() and not task.cancelling():
                task.cancel()

    async def get(self, db: Any, dispatch_id: str) -> dict[str, Any] | None:
        token = str(dispatch_id or "").strip()
        if not token:
            return None
        if token.startswith("factory_dispatch_shadow_"):
            row = deepcopy(self._shadows.get(token))
        else:
            row = await _call_optional_async(db, "get_strategy_factory_dispatch", token, default=None)
        if row is None:
            return None
        result = dict(row)
        if token in self.active_ids():
            result["background_task_active"] = True
        return result

    async def enqueue(
        self,
        db: Any,
        *,
        mode: FactoryExecutionMode,
        engine: str,
        target_codes: list[str],
        run: Callable[..., Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        shadow = mode == FactoryExecutionMode.STOCK_FIRST_OBSERVE_SHADOW
        prefix = "factory_dispatch_shadow_" if shadow else "factory_dispatch_"
        key = f"{prefix}{uuid4().hex[:12]}"
        metadata = {
            "engine_version": engine,
            "dispatch_concurrency_limit": self.limits.capacity,
            "parallel_full_cycles": self.limits.parallel,
            "target_codes": target_codes,
        }
        payload = {
            "dispatch_id": key,
            "status": "queued",
            "execution_mode": mode.value,
            "requested_at": self.now().isoformat(),
            "message": "Strategy Factory request queued.",
            "metadata": metadata,
        }

        async def update(status: str, message: str, *, fields: dict[str, Any] | None = None, **kwargs) -> None:
            stamp = "started_at" if status == "running" else "completed_at"
            changes = {
                "status": status,
                stamp: self.now().isoformat(),
                "message": message,
                "metadata": {**metadata, **(fields or {})},
                **kwargs,
            }
            if shadow:
                self._shadows[key].update(deepcopy(changes))
                return
            await _call_optional_async(db, "update_strategy_factory_dispatch", key, **changes)

        async def fail(exc: BaseException) -> None:
            cancelled = isinstance(exc, asyncio.CancelledError)
            primary = self._primaries.get(key)
            if primary is not None and self.closed:
                # Shutdown may cancel both the worker and the separately
                # shielded cycle. Wait for its terminal write before reporting.
                await primary.finished.wait()
            durable = primary.durable_status if primary else None
            status = normalize_run_status(durable).value.split("_", 1)[0]
            error = "cancelled" if cancelled else str(exc)
            try:
                await update(
                    status,
                    (
                        f"Strategy Factory dispatch recovered {durable} after a lost acknowledgement."
                        if status != "failed"
                        else f"Strategy Factory dispatch failed: {error}"
                    ),
                    error=error if status == "failed" else None,
                    run_id=primary.run_id if primary else None,
                    fields={
                        "error_type": type(exc).__name__,
                        "execution_error": error,
                        "result_status": durable,
                        **(primary.diagnostics if primary else {}),
                    },
                )
            except Exception:
                logger.exception("Could not persist terminal state for dispatch %s", key)

        async def worker() -> None:
            try:
                async with self._workers:
                    if self.closed:
                        raise asyncio.CancelledError()
                    self.running[key] = None
                    await update("running", "Strategy Factory dispatch running.")
                    result = await run(db, execution_mode=mode, dispatch_id=key, target_codes=target_codes)
                    # The dispatch contract has coarse terminal states. Retain
                    # the exact observation or partial subtype in metadata.
                    raw = normalize_run_status(result.get("status")).value
                    status = raw.split("_", 1)[0]
                    primary = self._primaries.get(key)
                    await update(
                        status,
                        f"Strategy Factory dispatch completed with status={status}.",
                        run_id=str(result.get("run_id") or "").strip() or None,
                        fields={
                            **(primary.diagnostics if primary else {}),
                            "result_status": result.get("status"),
                            "parity_status": (result.get("parity_result") or {}).get("status"),
                            "artifact_refs": list(result.get("artifact_refs") or []),
                            "degraded": status == "partial",
                        },
                    )
            except asyncio.CancelledError as exc:
                await fail(exc)
                raise
            except Exception as exc:
                logger.exception("Factory dispatch %s failed", key)
                await fail(exc)
            finally:
                self._primaries.pop(key, None)
                self.running.pop(key, None)
                self.tasks.pop(key, None)
                if shadow and len(self._shadows) > 256:
                    # Bound completed history without evicting pending workers.
                    oldest = next(item for item in self._shadows if item not in self.tasks)
                    self._shadows.pop(oldest)

        async with self._admission:
            if self.closed:
                raise RuntimeError("factory scheduler closed")
            try:
                if shadow:
                    self._shadows[key] = deepcopy(payload)
                    persisted = deepcopy(payload)
                else:
                    persisted = await _call_optional_async(
                        db, "create_strategy_factory_dispatch", payload, default=payload
                    )
                if self.closed:
                    raise asyncio.CancelledError()
            except asyncio.CancelledError as exc:
                await fail(exc)
                raise
            self.latest_id = key
            self.tasks[key] = asyncio.create_task(worker(), name=f"strategy-factory-dispatch:{key}")
        return {
            **dict(persisted or payload),
            "accepted": True,
            "queued": True,
            "already_running": False,
            "dispatch_concurrency_limit": self.limits.capacity,
            "parallel_full_cycles": self.limits.parallel,
            "active_dispatch_count": len(self.active_ids()),
        }
