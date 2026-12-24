"""Own a task-board claim and heartbeat for the entire serialized cycle."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any, AsyncIterator

from .policy import seconds

logger = logging.getLogger(__name__)


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except OSError as _swallowed:
        logger.warning("Factory reporting fallback: %s: %s", type(_swallowed).__name__, _swallowed)
        return False


def _block_stale_predecessors(board: Any) -> None:
    current_pid = os.getpid()
    active_run_once_tasks = board.list_tasks(
        statuses=("ready", "running"),
        task_type="research",
        title="Strategy factory run_once",
        limit=20,
    )
    blocked_active_count = 0
    for active_task in active_run_once_tasks:
        active_payload = dict(active_task.get("payload") or {})
        owner_pid = active_payload.get("owner_pid")
        try:
            owner_pid_int = int(owner_pid) if owner_pid is not None else 0
        except Exception:
            owner_pid_int = 0
        if owner_pid_int == current_pid:
            continue
        if owner_pid_int > 0 and _pid_exists(owner_pid_int):
            continue
        board.block_task(
            active_task["task_id"],
            "superseded by new StrategyFactory run_once after prior runner exit",
            claim_token=active_task.get("claim_token"),
        )
        blocked_active_count += 1
    if blocked_active_count:
        logger.warning(
            "StrategyFactory run_once: blocked %d active predecessor task_board run_once tasks",
            blocked_active_count,
        )


@dataclass(slots=True)
class CycleLease:
    board: Any
    task_id: str
    token: str | None
    ttl: int

    def heartbeat(self) -> None:
        self.board.heartbeat(self.task_id, self.token, ttl_seconds=self.ttl)

    async def keep_alive(self) -> None:
        floor = int(seconds("TASK_BOARD_HEARTBEAT_MIN_SEC", 30, 1))
        interval = max(floor, min(max(floor, self.ttl // 3), int(seconds("TASK_BOARD_HEARTBEAT_SEC", 60))))
        while True:
            await asyncio.sleep(interval)
            try:
                self.heartbeat()
            except Exception as exc:
                logger.debug("Factory task heartbeat failed: %s", exc)

    def complete(self, results: dict[str, Any]) -> None:
        summary = results.get("summary") or {}
        summary_keys = (
            "trace_id",
            "snapshot_completion_ratio",
            "snapshot_degraded",
            "candidates_spawned",
            "autonomy_generated",
            "autonomy_task_count",
            "autonomy_completed_task_count",
            "autonomy_failed_task_count",
        )
        completed = self.board.complete_task(
            self.task_id,
            claim_token=self.token,
            artifact_refs=list(results.get("artifact_refs") or []),
            result={
                **{key: results.get(key) for key in ("run_id", "status", "completed_at", "elapsed_seconds")},
                "summary": {key: summary.get(key) for key in summary_keys},
            },
        )
        results["task_board"] = {"task_id": self.task_id, "status": (completed or {}).get("status")}


@asynccontextmanager
async def claim_cycle(
    board: Any,
    *,
    execution_mode: str,
    dispatch_id: str | None,
    target_codes: list[str],
) -> AsyncIterator[CycleLease | None]:
    if board is None:
        yield None
        return
    try:
        board.reclaim_stale(
            block_task_types=("research", "quality_gate"),
            block_reason="stale factory task reclaimed before new StrategyFactory run_once",
        )
    except Exception as exc:
        logger.debug("Factory task reclamation failed: %s", exc)
    try:
        _block_stale_predecessors(board)
    except Exception as exc:
        logger.debug("Factory predecessor cleanup failed: %s", exc)
    row = board.create_task(
        task_type="research",
        title="Strategy factory run_once",
        payload={
            "execution_mode": execution_mode,
            "dispatch_id": dispatch_id,
            "owner_pid": os.getpid(),
            "target_codes": target_codes,
        },
    )
    ttl = int(seconds("TASK_BOARD_CLAIM_TTL_SEC", 1800, 300))
    lease = CycleLease(board, row["task_id"], None, ttl)
    heartbeat = None
    try:
        claimed = board.claim_task(lease.task_id, worker_id="strategy_factory_scheduler", ttl_seconds=ttl)
        if claimed is None:
            raise RuntimeError("StrategyFactory run_once could not claim its task")
        lease.token = claimed.get("claim_token")
        heartbeat = asyncio.create_task(
            lease.keep_alive(), name=f"strategy-factory-task-board-heartbeat:{lease.task_id}"
        )
        yield lease
    except (Exception, asyncio.CancelledError) as exc:
        reason = (
            "StrategyFactory run_once cancelled before completion"
            if isinstance(exc, asyncio.CancelledError)
            else str(exc)
        )
        try:
            board.block_task(lease.task_id, reason, claim_token=lease.token)
        except Exception as block_error:
            logger.debug("Could not block task %s: %s", lease.task_id, block_error)
        raise
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
