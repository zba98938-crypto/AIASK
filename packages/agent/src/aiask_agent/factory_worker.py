"""Fixed-runner subprocess worker for persisted factory runs."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import tempfile

from aiask_quant_core.runtime_paths import runtime_temp_dir
from pathlib import Path
from typing import Any
from uuid import uuid4

from aiask_quant_core.storage import close_db, get_db
from strategy_factory.api.factory_runs import ReleasePaused
from strategy_factory.api.runner_commands import FACTORY_RUNNERS, runner_environment, runner_python
from strategy_factory.api.runner_result import RESULT_CONTRACT_VERSION, RESULT_PATH_ENV

logger = logging.getLogger(__name__)
WORKER_HEARTBEAT_SECONDS = 10.0
WORKER_EXIT_NO_CLAIM = 3


def _runner_command(factory: str, params: dict[str, Any]) -> list[str]:
    command = [runner_python(), "-m", FACTORY_RUNNERS[factory]]
    if factory == "strategy_factory":
        command.extend(["--once", "--json"])
        if params.get("dry_run"):
            command.append("--dry-run")
        if params.get("codes"):
            command.extend(["--codes", *[str(item) for item in list(params["codes"])[:1000]]])
    elif factory == "factor_mining":
        command.append("--once")
        if params.get("candidate_count") is not None:
            command.extend(["--candidates", str(max(1, min(int(params["candidate_count"]), 1000)))])
        if params.get("evolution_generations") is not None:
            command.extend(["--generations", str(max(0, min(int(params["evolution_generations"]), 100)))])
        if params.get("engines"):
            command.extend(["--engines", *[str(item) for item in list(params["engines"])[:20]]])
        if params.get("codes"):
            command.extend(["--codes", *[str(item) for item in list(params["codes"])[:1000]]])
    elif factory == "incubation":
        command.append("--json")
        if params.get("dry_run"):
            command.append("--dry-run")
    else:
        command.append("--once")
        command.append("--allow-network" if params.get("allow_network", False) else "--no-network")
        if params.get("codes"):
            command.extend(["--codes", *[str(item) for item in list(params["codes"])[:1000]]])
        if params.get("lookback_days") is not None:
            command.extend(["--notice-days", str(max(1, min(int(params["lookback_days"]), 365)))])
    return command


def _last_json(stdout: str) -> dict[str, Any]:
    """Read the last complete standalone object, never a nested log fragment.

    This is a compatibility path for older runners. Current runners use the
    atomic result channel. JSON must begin in column zero, as emitted by all
    runner CLIs, and an incomplete object invalidates the trailing result.
    """
    decoder = json.JSONDecoder()
    best: dict[str, Any] = {}
    consumed = 0
    for match in re.finditer(r"(?m)^\{", stdout):
        index = match.start()
        if index < consumed:
            continue
        try:
            value, end = decoder.raw_decode(stdout, index)
        except json.JSONDecodeError:
            best = {}
            continue
        consumed = end
        if isinstance(value, dict):
            best = value
    return best


class InvalidRunnerResult(ValueError):
    """The child exited without a valid result for this factory."""


def _read_result(path: Path, factory: str, stdout: str) -> dict[str, Any]:
    if not path.exists():
        return _last_json(stdout)
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InvalidRunnerResult(f"invalid factory result file: {exc}") from exc
    if (
        not isinstance(envelope, dict)
        or envelope.get("contract_version") != RESULT_CONTRACT_VERSION
        or envelope.get("factory") != factory
        or not isinstance(envelope.get("result"), dict)
    ):
        raise InvalidRunnerResult("factory result envelope contract/scope mismatch")
    return envelope["result"]


def _outcome(result: dict[str, Any], exit_code: int) -> tuple[str, str | None, list[str], str | None]:
    raw_status = str(result.get("status") or result.get("raw_status") or "").strip().lower() or None
    quality_flags = [str(item) for item in list(result.get("quality_flags") or [])]
    error = str(result.get("error") or "").strip() or None
    non_success_statuses = {"partial", "partial_infra", "partial_llm", "degraded", "blocked", "skipped", "cancelled", "canceled"}
    if exit_code != 0 or (result.get("success") is False and raw_status not in non_success_statuses):
        return "failed", raw_status, quality_flags, error or f"runner exited with code {exit_code}"
    known_statuses = {
        "failed", "error", "partial", "partial_infra", "partial_llm", "degraded",
        "blocked", "skipped", "cancelled", "canceled", "success", "succeeded",
        "completed", "success_observe_only", "success_no_submission", "success_no_strategy", "dry_run",
    }
    if raw_status not in known_statuses and not (raw_status is None and result.get("success") is True):
        return "failed", raw_status, quality_flags, "invalid_runner_result: missing or unknown terminal status"
    # A runner that reports failure but exits 0 must not fall through to
    # "succeeded" (see _failure_kind's "runner_reported_failure" case, which the
    # original ordering could never reach).
    if raw_status in {"failed", "error"}:
        return "failed", raw_status, quality_flags, error or "runner reported failure"
    if raw_status in {"partial", "partial_infra", "partial_llm", "degraded"} or quality_flags:
        return "partial", raw_status, quality_flags, error
    if raw_status in {"blocked", "skipped"}:
        return "blocked", raw_status, quality_flags, error
    if raw_status in {"cancelled", "canceled"}:
        return "cancelled", raw_status, quality_flags, error
    if raw_status in {"success", "succeeded", "completed", "success_observe_only", "success_no_submission", "success_no_strategy", "dry_run"}:
        return "succeeded", raw_status, quality_flags, error
    if raw_status is None and result.get("success") is True:
        return "succeeded", raw_status, quality_flags, error
    return "failed", raw_status, quality_flags, "invalid_runner_result: missing or unknown terminal status"


def _failure_kind(target: str, exit_code: int) -> str | None:
    """Classify a terminal outcome so operators can tell failure modes apart."""
    if target == "failed":
        return "runner_nonzero_exit" if exit_code != 0 else "runner_reported_failure"
    if target == "partial":
        return "runner_partial"
    if target == "blocked":
        return "runner_blocked"
    return None


async def _execute(run_id: str) -> int:
    from strategy_factory.api.runtime import register_factory_schema

    register_factory_schema()
    db = get_db()
    await db.initialize()
    await db.recover_stale_factory_runs(
        stale_after_seconds=max(30, int(os.getenv("AIASK_FACTORY_STALE_AFTER_SECONDS", "900")))
    )
    owner_id = f"factory-worker-{os.getpid()}-{uuid4().hex[:8]}"
    try:
        run = await db.claim_factory_run(run_id, owner_id=owner_id, pid=os.getpid())
    except ReleasePaused:
        return WORKER_EXIT_NO_CLAIM
    if run is None:
        return WORKER_EXIT_NO_CLAIM
    stderr = ""
    try:
        params = dict(run.get("params") or {})
        if os.getenv("AIASK_FACTORY_TEST_MODE") == "1" and isinstance(params.get("_test_result"), dict):
            await asyncio.sleep(float(params.get("_test_delay_seconds") or 0))
            result = dict(params["_test_result"])
            exit_code = int(params.get("_test_exit_code") or 0)
            stderr = ""
        else:
            command = _runner_command(str(run["factory"]), params)
            with tempfile.TemporaryDirectory(dir=runtime_temp_dir(), prefix="aiask-factory-result-") as result_dir:
                result_path = Path(result_dir) / "result.json"
                child_env = runner_environment()
                child_env[RESULT_PATH_ENV] = str(result_path)
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=child_env,
                )
                # Keep the same read task across heartbeats. Cancelling a new
                # communicate() every ten seconds discards already-read bytes.
                communication = asyncio.create_task(process.communicate())
                try:
                    while True:
                        try:
                            stdout_bytes, stderr_bytes = await asyncio.wait_for(asyncio.shield(communication), timeout=WORKER_HEARTBEAT_SECONDS)
                            break
                        except asyncio.TimeoutError:
                            if not await db.heartbeat_factory_run(run_id, owner_id=owner_id, phase="runner_active"):
                                raise RuntimeError("factory worker lease was lost")
                finally:
                    if process.returncode is None:
                        process.terminate()
                        try:
                            await asyncio.wait_for(asyncio.shield(communication), timeout=10)
                        except asyncio.TimeoutError:
                            process.kill()
                    await communication
                exit_code = int(process.returncode or 0)
                stdout = stdout_bytes.decode("utf-8", errors="replace")
                stderr = stderr_bytes.decode("utf-8", errors="replace")[-8192:]
                result = _read_result(result_path, str(run["factory"]), stdout)
        target, raw_status, quality_flags, error = _outcome(result, exit_code)
        blockers = [str(item) for item in list(result.get("blockers") or [])]
        completed = await db.transition_factory_run(
            run_id,
            target,
            expected_status="running",
            expected_owner_id=owner_id,
            phase="completed",
            exit_code=exit_code,
            summary=result or {"stderr_tail": stderr[-2000:]},
            # stderr used to be persisted only when the runner produced no
            # parsable JSON, so a failing-but-chatty run discarded the one thing
            # needed to diagnose it. Always keep a bounded tail.
            stderr_tail=stderr or None,
            failure_kind="runner_invalid_result" if str(error or "").startswith("invalid_runner_result:") else _failure_kind(target, exit_code),
            quality_flags=quality_flags,
            blockers=blockers,
            raw_status=raw_status,
            error=error,
        )
        if completed is None:
            logger.warning("Factory run %s lost its lease before recording its outcome", run_id)
            return WORKER_EXIT_NO_CLAIM
        return 0 if target in {"succeeded", "partial", "blocked"} else 1
    except asyncio.TimeoutError as exc:
        await db.transition_factory_run(
            run_id,
            "failed",
            expected_status="running",
            expected_owner_id=owner_id,
            phase="worker_failed",
            failure_kind="runner_timeout",
            stderr_tail=stderr or None,
            error=f"factory runner timed out: {exc}",
        )
        return 1
    except Exception as exc:
        await db.transition_factory_run(
            run_id,
            "failed",
            expected_status="running",
            expected_owner_id=owner_id,
            phase="worker_failed",
            failure_kind=("runner_invalid_result" if isinstance(exc, InvalidRunnerResult) else
                          "lease_lost" if "lease was lost" in str(exc) else "worker_exception"),
            stderr_tail=stderr or None,
            error=str(exc),
        )
        return 1
    finally:
        await db.release_factory_lock(run_id, owner_id=owner_id)


async def _drain(limit: int) -> int:
    from strategy_factory.api.runtime import register_factory_schema

    register_factory_schema()
    db = get_db()
    await db.initialize()
    await db.recover_stale_factory_runs(
        stale_after_seconds=max(30, int(os.getenv("AIASK_FACTORY_STALE_AFTER_SECONDS", "900")))
    )
    queued = await db.list_factory_runs(status="queued", limit=max(1, min(limit, 200)))
    exit_code = 0
    for run in reversed(queued):
        result = await _execute(str(run["run_id"]))
        if result not in {0, WORKER_EXIT_NO_CLAIM}:
            exit_code = result
    return exit_code


async def _main(run_id: str | None, drain_limit: int | None) -> int:
    try:
        if run_id:
            return await _execute(run_id)
        return await _drain(drain_limit or 100)
    finally:
        await close_db()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Execute one persisted AIASK factory run")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run-id")
    mode.add_argument("--drain", action="store_true")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    return asyncio.run(_main(args.run_id, args.limit if args.drain else None))


if __name__ == "__main__":
    raise SystemExit(main())
