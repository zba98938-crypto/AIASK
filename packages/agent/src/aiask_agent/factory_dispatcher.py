"""ActionIntent-gated persistent dispatcher for the four factory workers."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiask_quant_core.storage import get_db
from strategy_factory.api import normalize_factory_name
from strategy_factory.api.runner_commands import runner_environment

from .factory_worker import WORKER_EXIT_NO_CLAIM
from .intents import ActionIntentStore

logger = logging.getLogger(__name__)


# How long to wait for an immediate startup crash before treating the worker as
# launched. Import failures surface well inside this window.
_STARTUP_GRACE_SECONDS = 2.0
_OUTPUT_TAIL_CHARS = 4096
# A UTF-8 character takes at most four bytes.
_OUTPUT_TAIL_BYTES = 4 * _OUTPUT_TAIL_CHARS


class FactoryDispatchRejected(PermissionError):
    pass


def _worker_env() -> dict[str, str]:
    """Use the same source selection as the final runner subprocess."""
    return runner_environment()


def _startup_failure(process: subprocess.Popen[bytes]) -> tuple[int, str] | None:
    """Capture an early nonzero exit while continuing to drain and reap the child."""
    finished = threading.Event()
    tail = bytearray()

    def drain() -> None:
        try:
            if process.stdout is not None:
                with process.stdout as stream:
                    while chunk := stream.read1(_OUTPUT_TAIL_BYTES):
                        tail.extend(chunk)
                        del tail[:-_OUTPUT_TAIL_BYTES]
        except OSError:
            logger.warning("Could not read factory worker output", exc_info=True)
        finally:
            process.wait()
            finished.set()

    # A persistent worker can outlive the request and must never block on an
    # unread pipe once the startup grace period ends.
    threading.Thread(target=drain, name="factory-worker-output", daemon=True).start()
    if not finished.wait(_STARTUP_GRACE_SECONDS):
        return None
    exit_code = int(process.returncode or 0)
    if exit_code == 0:
        # The worker exited normally before the grace period elapsed.
        return None
    return exit_code, tail.decode("utf-8", errors="replace")[-_OUTPUT_TAIL_CHARS:]


async def _mark_launch_failed(
    db: Any,
    run_id: str,
    *,
    command: list[str],
    started_at: str,
    failure_kind: str,
    error: str,
    stderr_tail: str | None,
    exit_code: int | None = None,
    attempt_count: int = 0,
) -> None:
    """Fail only the unclaimed attempt that this dispatch tried to start."""
    await db.transition_factory_run(
        run_id,
        "failed",
        expected_status="queued",
        expected_attempt_count=attempt_count,
        phase="worker_launch_failed",
        worker_started_at=started_at,
        worker_command=" ".join(command),
        failure_kind=failure_kind,
        stderr_tail=stderr_tail,
        exit_code=exit_code,
        error=error,
    )


def _verified_intent(intent_id: str, intent_db_path: str) -> dict[str, Any]:
    if not intent_id or not intent_db_path:
        raise FactoryDispatchRejected("factory dispatch requires an executing ActionIntent")
    intent = ActionIntentStore(Path(intent_db_path)).get(intent_id)
    if intent is None:
        raise FactoryDispatchRejected("factory dispatch ActionIntent was not found")
    if str(intent.get("status") or "") != "executing":
        raise FactoryDispatchRejected("factory dispatch ActionIntent is not executing")
    if (str(intent.get("target_tool") or ""), str(intent.get("target_action") or "")) != (
        "factory_control",
        "run",
    ):
        raise FactoryDispatchRejected("factory dispatch ActionIntent scope mismatch")
    return intent


async def dispatch_factory_run(params: dict[str, Any]) -> dict[str, Any]:
    payload = dict(params or {})
    intent_id = str(payload.pop("_intent_id", "") or "").strip()
    intent_db_path = str(payload.pop("_intent_db_path", "") or "").strip()
    _verified_intent(intent_id, intent_db_path)

    factory = normalize_factory_name(payload.get("factory")).value
    idempotency_key = str(payload.get("idempotency_key") or intent_id).strip()
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    run_params = dict(payload.get("params") or {})
    from strategy_factory.api.runtime import register_factory_schema

    register_factory_schema()
    db = get_db()
    await db.initialize()
    run = await db.request_factory_run(
        {
            "factory": factory,
            "idempotency_key": idempotency_key,
            "request_id": intent_id,
            "mode": str(payload.get("mode") or "once"),
            "params": run_params,
        }
    )
    if run.get("deduplicated") and run.get("status") != "queued":
        return {
            "success": True,
            "data": {"run": run, "worker_started": False},
            "error": None,
        }

    run_id = str(run["run_id"])
    attempt_count = int(run.get("attempt_count") or 0)
    env = _worker_env()
    command = [sys.executable, "-m", "aiask_agent.factory_worker", "--run-id", run_id]
    started_at = datetime.now(timezone.utc).isoformat()

    try:
        process = subprocess.Popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            # Both streams used to go to DEVNULL, so a worker that died during
            # import (e.g. ModuleNotFoundError) left no trace at all and the run
            # sat in `queued` forever. Merge them into one pipe: a startup crash
            # can surface on either stream (traceback on stderr, a bare print or
            # argparse message on stdout) and interleaved order is what makes the
            # tail readable. The merged tail is persisted as `stderr_tail`.
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
            close_fds=os.name != "nt",
        )
    except OSError as exc:
        await _mark_launch_failed(
            db,
            run_id,
            command=command,
            started_at=started_at,
            failure_kind="worker_spawn_failed",
            error=f"could not spawn factory worker: {exc}",
            stderr_tail=None,
            attempt_count=attempt_count,
        )
        return {
            "success": False,
            "data": {"run": await db.get_factory_run(run_id), "worker_started": False},
            "error": f"could not spawn factory worker: {exc}",
            "error_code": "FACTORY_WORKER_SPAWN_FAILED",
        }

    # A worker that fails on import dies within milliseconds. Give it a short
    # grace period so that failure is reported here instead of silently leaving
    # the run queued until the stale-recovery sweep notices much later.
    startup_error = await asyncio.to_thread(_startup_failure, process)
    if startup_error is not None:
        exit_code, stderr_tail = startup_error
        if exit_code == WORKER_EXIT_NO_CLAIM:
            return {
                "success": True,
                "data": {"run": await db.get_factory_run(run_id) or run, "worker_started": False},
                "error": None,
            }
        await _mark_launch_failed(
            db,
            run_id,
            command=command,
            started_at=started_at,
            failure_kind="worker_start_failed",
            error=f"factory worker exited during startup with code {exit_code}",
            stderr_tail=stderr_tail,
            exit_code=exit_code,
            attempt_count=attempt_count,
        )
        return {
            "success": False,
            "data": {
                "run": await db.get_factory_run(run_id),
                "worker_started": False,
                "worker_exit_code": exit_code,
                "worker_stderr_tail": stderr_tail,
            },
            "error": f"factory worker exited during startup with code {exit_code}",
            "error_code": "FACTORY_WORKER_START_FAILED",
        }

    # Diagnostics only: the worker owns the state machine and may already have
    # driven this run to a terminal state while we were watching for a startup
    # crash, so this must not attempt a status transition.
    await db.record_factory_worker_launch(
        run_id,
        worker_started_at=started_at,
        worker_command=" ".join(command),
        pid=process.pid,
        expected_attempt_count=attempt_count,
    )
    return {
        "success": True,
        "data": {
            "run": await db.get_factory_run(run_id) or run,
            "worker_started": True,
            "worker_pid": process.pid,
        },
        "error": None,
    }


__all__ = ["FactoryDispatchRejected", "dispatch_factory_run"]
