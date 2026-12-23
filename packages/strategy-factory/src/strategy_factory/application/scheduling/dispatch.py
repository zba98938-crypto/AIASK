"""Persist and drain ad-hoc factory requests under one bounded worker queue."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
from typing import Any, Awaitable, Callable
from uuid import uuid4

from ...contracts.stage import normalize_run_status
from ..factory_execution import FactoryExecutionMode
from ..runtime import _call_optional_async
from .lifecycle import PrimaryRun
from .policy import DispatchLimits
from .receipts import has_negative_flag, require_write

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
        self._recoveries: dict[str, dict[str, Any]] = {}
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
        if token in self._recoveries:
            row = deepcopy(self._recoveries[token])
            metadata = row["metadata"]
            if metadata.get("dispatch_readback_error") and not metadata.get("durable_dispatch_status"):
                # A subsequent status poll can resolve an outage. It must
                # never re-run the primary or issue a speculative write.
                stored, _ = await self._readback(db, token, row.get("run_id"))
                if (
                    stored and stored.get("status") == metadata.get("attempted_dispatch_status")
                    and stored.get("run_id") == row.get("run_id")
                ):
                    metadata["durable_dispatch_status"] = stored["status"]
                    row = {**stored, "metadata": metadata}
                    self._recoveries[token] = deepcopy(row)
        elif token.startswith("factory_dispatch_shadow_"):
            row = deepcopy(self._shadows.get(token))
        else:
            row = await _call_optional_async(db, "get_strategy_factory_dispatch", token, default=None)
        if not isinstance(row, Mapping):
            return None
        result = dict(row)
        if token in self.active_ids():
            result["background_task_active"] = True
        return result

    @staticmethod
    async def _write_update(db: Any, key: str, changes: dict[str, Any]) -> None:
        operation = "update_strategy_factory_dispatch"
        receipt = await _call_optional_async(db, operation, key, **changes)
        require_write(
            operation, receipt, identity={"dispatch_id": key}, status=changes["status"], error=changes.get("error")
        )
        if isinstance(receipt, Mapping) and "run_id" in receipt and receipt["run_id"] != changes.get("run_id"):
            raise RuntimeError(f"{operation} returned a different run_id")

    @staticmethod
    async def _readback(db: Any, key: str, run_id: str | None) -> tuple[Mapping[str, Any] | None, str | None]:
        try:
            row = await _call_optional_async(db, "get_strategy_factory_dispatch", key)
        except Exception as exc:
            logger.warning("Could not verify dispatch %s: %s", key, exc)
            return None, str(exc) or type(exc).__name__
        if (
            not isinstance(row, Mapping)
            or row.get("dispatch_id") != key
            or has_negative_flag(row)
            or (row.get("run_id") is not None and row["run_id"] != run_id)
            or (row.get("status") != "failed" and row.get("error"))
        ):
            return None, "dispatch readback missing, rejected or mismatched"
        return row, None

    async def _recover_terminal(
        self, db: Any, payload: dict[str, Any], changes: dict[str, Any], exc: BaseException
    ) -> None:
        # A primary's durable run and the dispatch are separate writes. Never
        # infer a committed dispatch from the outcome of the primary.
        key = payload["dispatch_id"]
        logger.warning("Dispatch %s terminal write not acknowledged: %s", key, exc)
        stored, read_error = await self._readback(db, key, changes.get("run_id"))
        verified = (
            stored is not None
            and stored.get("status") == changes["status"]
            and stored.get("run_id") == changes.get("run_id")
        )
        metadata = {
            **changes["metadata"],
            "dispatch_write_acknowledged": False,
            "dispatch_write_error": str(exc) or type(exc).__name__,
            "durable_dispatch_status": changes["status"] if verified else None,
        }
        if verified:
            record = {**stored, "metadata": metadata}
        else:
            failure = {
                **changes,
                "status": "failed",
                "error": changes.get("error") or str(exc),
                "message": "Strategy Factory dispatch terminal write unconfirmed.",
                "metadata": metadata,
            }
            # Only a matching non-terminal row justifies a failure marker.
            # Missing readback is not proof that the first write failed.
            if stored is None or stored.get("status") not in ("queued", "running"):
                metadata["dispatch_readback_error"] = read_error or "conflicting dispatch outcome"
                metadata["attempted_dispatch_status"] = changes["status"]
            elif changes["status"] != "failed":
                try:
                    await self._write_update(db, key, failure)
                    return
                except Exception as terminal_error:
                    logger.warning("Dispatch %s failure write not acknowledged: %s", key, terminal_error)
                    metadata["terminal_marker_error"] = str(terminal_error)
                    metadata["dispatch_readback_error"] = "failure marker unconfirmed"
                    metadata["attempted_dispatch_status"] = changes["status"]
            record = {**payload, **failure}
        # Keep readback diagnostics even when the repository cannot save them.
        self._recoveries[key] = deepcopy(record)
        if len(self._recoveries) > 256:
            self._recoveries.pop(next(iter(self._recoveries)))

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

        terminal_started = False

        async def update(status: str, message: str, *, fields: dict[str, Any] | None = None, **kwargs) -> None:
            nonlocal terminal_started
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
            if not callable(getattr(db, "update_strategy_factory_dispatch", None)):
                return
            terminal_started = status != "running"
            try:
                await self._write_update(db, key, changes)
            except (Exception, asyncio.CancelledError) as exc:
                if status == "running":
                    raise
                await self._recover_terminal(db, payload, changes, exc)
                if isinstance(exc, asyncio.CancelledError):
                    raise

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
                if not terminal_started:
                    await fail(exc)
                raise
            except Exception as exc:
                logger.exception("Factory dispatch %s failed", key)
                if not terminal_started:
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
                elif callable(getattr(db, "create_strategy_factory_dispatch", None)):
                    operation = "create_strategy_factory_dispatch"
                    receipt = await _call_optional_async(db, operation, payload)
                    row = require_write(operation, receipt, identity={"dispatch_id": key}, status="queued")
                    persisted = {**payload, **row}
                else:
                    persisted = payload
                if self.closed:
                    raise asyncio.CancelledError()
            except asyncio.CancelledError as exc:
                await fail(exc)
                raise
            self.latest_id = key
            self.tasks[key] = asyncio.create_task(worker(), name=f"strategy-factory-dispatch:{key}")
        return {
            **persisted,
            "accepted": True,
            "queued": True,
            "already_running": False,
            "dispatch_concurrency_limit": self.limits.capacity,
            "parallel_full_cycles": self.limits.parallel,
            "active_dispatch_count": len(self.active_ids()),
        }
