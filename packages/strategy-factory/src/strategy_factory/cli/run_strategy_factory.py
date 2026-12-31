#!/usr/bin/env python3
"""Run Strategy Factory from the maintained package runtime.

This script is intentionally thin: process lifecycle belongs here, while the
factory implementation stays in ``packages/strategy-factory``.  It is safe by
default for trading operations: live/broker writes are disabled in the child
environment unless a caller has explicitly configured otherwise outside this
runner.
"""

from __future__ import annotations

import argparse
import asyncio

from aiask_quant_core.storage import run_with_db_cleanup
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from aiask_quant_core.runtime_paths import resolve_sqlite_path as default_sqlite_path
from aiask_quant_core.runtime_paths import runtime_home

from ._bootstrap import ensure_runtime_dirs, require_runtime
from ..application.cycle.production import codes as unique_codes, identity
from ..application.scheduling.dispatch_results import cycle_receipt, dispatch_terminal, summarize_dispatches
from ..application.scheduling.receipts import require_write

DEFAULT_INTERVAL_SEC = 300


def _configure_runtime_env() -> None:
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    canonical_runtime_home = runtime_home()
    os.environ["AIASK_RUNTIME_HOME"] = str(canonical_runtime_home)
    ensure_runtime_dirs()
    if "AIASK_SQLITE_PATH" not in os.environ and "AKSHARE_MCP_SQLITE_PATH" not in os.environ:
        default_db_path = default_sqlite_path()
        os.environ["AIASK_SQLITE_PATH"] = str(default_db_path)
        os.environ["AKSHARE_MCP_SQLITE_PATH"] = str(default_db_path)
    os.environ["LIVE_TRADING_ENABLED"] = "0"
    os.environ["LIVE_TRADING_ALLOW_WRITE"] = "0"
    os.environ["BROKER_ALLOW_WRITE"] = "0"
    os.environ["LIVE_TRADING_READ_ONLY"] = "1"
    os.environ["BROKER_READ_ONLY"] = "1"


def _timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _json_default(value: Any) -> str:
    try:
        return value.isoformat()
    except Exception:
        return str(value)


def _summary_error(data: dict[str, Any]) -> str:
    summary = data.get("summary")
    if isinstance(summary, dict):
        return str(summary.get("error") or "")
    return ""


def _normalize_cycle_result(result: Any, *, elapsed_seconds: float | None = None) -> dict[str, Any]:
    data = dict(result) if isinstance(result, dict) else {"status": "unknown", "result": result}
    if elapsed_seconds is not None:
        data["elapsed_seconds"] = elapsed_seconds
    status = str(data.get("status") or "unknown").lower()
    degraded = status.startswith("partial")
    if degraded:
        data["degraded"] = True
    if "dispatches" in data:
        technical_success = data.get("technical_success") is True
        product_success = technical_success and data.get("product_success") is True
        reason = data.get("product_reason") or (data.get("summary") or {}).get("skip_reason")
        run_ids = unique_codes(data.get("run_ids"))
    else:
        receipt = cycle_receipt(data)
        technical_success = receipt["technical_success"]
        product_success = receipt["product_success"]
        reason = receipt["product_reason"]
        run_ids = unique_codes([data.get("run_id")])
    error = str(data.get("error") or _summary_error(data) or "")
    payload = {
        "success": product_success,
        "product_success": product_success,
        "product_reason": reason,
        "technical_success": technical_success,
        "run_id": run_ids[0] if len(run_ids) == 1 else None,
        "run_ids": run_ids,
        "process_healthy": True,
        "status": status,
        "data": data,
    }
    if error and not product_success:
        payload["error"] = error
    return payload


def _resolve_runner_interval_sec(value: int | None = None, *, now: datetime | None = None) -> int:
    if value is not None:
        return max(1, int(value))
    raw = os.getenv("STRATEGY_FACTORY_RUNNER_INTERVAL_SEC")
    if not raw:
        current = now or datetime.now(ZoneInfo("Asia/Shanghai"))
        if current.tzinfo is None:
            current = current.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        local = current.astimezone(ZoneInfo("Asia/Shanghai"))
        in_market_hours = local.weekday() < 5 and (
            (local.hour == 9 and local.minute >= 30)
            or 10 <= local.hour < 15
            or (local.hour == 15 and local.minute == 0)
        )
        raw = os.getenv(
            "STRATEGY_FACTORY_MARKET_HOURS_INTERVAL_SEC"
            if in_market_hours
            else "STRATEGY_FACTORY_OFF_HOURS_INTERVAL_SEC"
        )
    try:
        return max(1, int(str(raw or DEFAULT_INTERVAL_SEC).strip()))
    except Exception:
        return DEFAULT_INTERVAL_SEC


def _resolve_db_path() -> Path:
    return default_sqlite_path()


def _load_default_universe(limit: int | None) -> list[str]:
    db_path = _resolve_db_path()
    if not db_path.exists():
        return []
    max_rows = max(1, min(int(limit or 500), 5000))
    conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
    try:
        rows = conn.execute(
            """
            SELECT stock_code
            FROM stocks
            WHERE COALESCE(stock_code, '') <> ''
            ORDER BY stock_code
            LIMIT ?
            """,
            (max_rows,),
        ).fetchall()
        return [str(row[0]).strip() for row in rows if str(row[0] or "").strip()]
    finally:
        conn.close()


def _apply_dispatch_env(args: argparse.Namespace) -> None:
    if args.parallel_full_cycles:
        os.environ["STRATEGY_FACTORY_ALLOW_PARALLEL_FULL_CYCLES"] = "1"
    if args.dispatch_concurrency is not None:
        os.environ["STRATEGY_FACTORY_MAX_CONCURRENT_DISPATCHES"] = str(args.dispatch_concurrency)
    if args.execution_mode:
        os.environ["STRATEGY_FACTORY_EXECUTION_MODE"] = str(args.execution_mode)


def _load_strategy_factory_runtime_kwargs(db: Any | None = None) -> dict[str, Any]:
    _configure_runtime_env()
    from strategy_factory.api.runtime import build_scheduler_runtime_kwargs
    from strategy_factory.runtime.default_bootstrap import (
        ensure_default_runtime_services,
    )

    ensure_default_runtime_services()
    from ..runtime.composition import compatibility_providers

    return build_scheduler_runtime_kwargs(db=db, providers=compatibility_providers())


def _build_scheduler(runtime_kwargs):
    from strategy_factory.api import get_strategy_factory_scheduler
    return get_strategy_factory_scheduler(**runtime_kwargs)


class StrategyFactoryRunner:
    def __init__(
        self,
        *,
        interval_sec: int | None = None,
        execution_mode: str | None = None,
        target_codes: list[str] | None = None,
        dispatch_run: bool = False,
        run_once: bool = False,
        dispatch_run_mode: bool | None = None,
        dispatch_concurrency_limit: int | None = None,
        dispatch_shard_size: int | None = None,
        dispatch_default_universe: bool = False,
        dispatch_default_universe_limit: int | None = None,
        claim_external: bool = True,
    ) -> None:
        self.interval_sec = _resolve_runner_interval_sec(interval_sec)
        self.execution_mode = execution_mode
        self.target_codes = list(target_codes or [])
        self.dispatch_run = bool(dispatch_run if dispatch_run_mode is None else dispatch_run_mode)
        self.run_once_mode = bool(run_once)
        self.dispatch_concurrency_limit = dispatch_concurrency_limit
        self.dispatch_shard_size = max(1, int(dispatch_shard_size or 0)) if dispatch_shard_size else None
        self.dispatch_default_universe = bool(dispatch_default_universe)
        self.dispatch_default_universe_limit = dispatch_default_universe_limit
        self._runtime_kwargs = None
        self._scheduler = None
        self._run_count = 0
        self._success_count = 0
        self._partial_count = 0
        self._failure_count = 0
        self._active_dispatch: dict[str, Any] | None = None
        self._pending_batch_dispatch: str | None = None
        self._claim_external = claim_external

    async def _execute_cycle(self) -> dict[str, Any]:
        if self._scheduler is None:
            self._runtime_kwargs = _load_strategy_factory_runtime_kwargs()
            self._scheduler = _build_scheduler(self._runtime_kwargs)
        runtime_kwargs = self._runtime_kwargs
        scheduler = self._scheduler
        if self.dispatch_run or len(self.target_codes) > 40:
            return await self._execute_dispatch_run_batch(scheduler, runtime_kwargs)
        claim = await self._claim_queued_dispatch(runtime_kwargs) if self._claim_external else None
        if claim:
            return await self._run_claimed(scheduler, claim)
        return await scheduler.run_once(
            execution_mode=self.execution_mode,
            target_codes=self.target_codes,
        )

    async def run_once(self) -> dict[str, Any]:
        started = datetime.now().astimezone()
        result = await self._execute_cycle()
        return _normalize_cycle_result(
            result,
            elapsed_seconds=(datetime.now().astimezone() - started).total_seconds(),
        )

    async def aclose(self):
        scheduler, self._scheduler = self._scheduler, None
        self._runtime_kwargs = None
        if scheduler is not None and callable(getattr(scheduler, "shutdown", None)):
            await scheduler.shutdown()

    async def _claim_queued_dispatch(self, runtime_kwargs: dict[str, Any]) -> dict[str, Any] | None:
        db_provider = runtime_kwargs.get("db_provider")
        if not callable(db_provider):
            return None
        db = db_provider()
        list_dispatches = getattr(db, "list_strategy_factory_dispatches", None)
        update_dispatch = getattr(db, "update_strategy_factory_dispatch", None)
        if not callable(list_dispatches) or not callable(update_dispatch):
            return None
        rows = await list_dispatches(status="queued", limit=100)
        dispatch = next((
            row for row in rows if row.get("status") == "queued" and not row.get("run_id")
            and (row.get("metadata") or {}).get("runner") in {None, "external"}
            and not (row.get("metadata") or {}).get("engine_version")
        ), None)
        if not dispatch or not (key := identity(dispatch.get("dispatch_id"))):
            return None
        metadata = dict(dispatch.get("metadata") or {})
        metadata["runner"] = "standalone"
        claimed = await update_dispatch(
            dispatch_id=key, expected_status="queued", started_at=_timestamp(),
            status="running",
            metadata=metadata,
        )
        if claimed is None:
            return None
        receipt = require_write(
            "claim dispatch", claimed, identity={"dispatch_id": key}, status="running",
        )
        claimed = {**dispatch, "status": "running", "metadata": metadata, **receipt}
        self._active_dispatch = {**claimed, "_db": db}
        return claimed

    async def _run_claimed(self, scheduler: Any, claim: dict) -> dict:
        key = claim["dispatch_id"]
        metadata = dict(claim["metadata"])
        targets = unique_codes(metadata.get("target_codes"))
        try:
            if len(targets) > 40 or metadata.get("audit_incomplete") or metadata.get("storage_mode") == "dropped_large_payload":
                raise ValueError("external dispatch requires a complete scope of at most 40 target codes")
            result = await scheduler.run_once(
                dispatch_id=key, execution_mode=claim.get("execution_mode") or self.execution_mode,
                target_codes=targets,
            )
        except (asyncio.CancelledError, Exception) as exc:
            await self._mark_active_dispatch_failed(exc)
            raise
        terminal = dispatch_terminal(key, result, targets)
        metadata.update(terminal.pop("fields"))
        db = self._active_dispatch["_db"]
        self._active_dispatch = None
        stored = await db.update_strategy_factory_dispatch(
            dispatch_id=key, expected_status="running", **terminal, completed_at=_timestamp(), metadata=metadata,
        )
        require_write(
            "finish dispatch", stored, identity={"dispatch_id": key, "run_id": terminal["run_id"]},
            status=terminal["status"], error=terminal["error"],
        )
        if metadata.get("product_reason") == "dispatch_id_mismatch":
            raise RuntimeError("Returned cycle has a different dispatch ID")
        result["dispatch_id"] = key
        return result

    async def _mark_active_dispatch_failed(self, error: BaseException) -> None:
        active = self._active_dispatch
        if not active:
            return
        db = active.get("_db")
        update_dispatch = getattr(db, "update_strategy_factory_dispatch", None)
        if callable(update_dispatch):
            metadata = dict(active.get("metadata") or {})
            metadata["cancelled"] = isinstance(error, asyncio.CancelledError)
            metadata["error_type"] = error.__class__.__name__
            await update_dispatch(
                dispatch_id=str(active.get("dispatch_id")),
                status="failed", expected_status="running", completed_at=_timestamp(),
                error="cancelled" if isinstance(error, asyncio.CancelledError) else str(error),
                metadata=metadata,
            )
        self._active_dispatch = None

    async def _execute_dispatch_run_batch(self, scheduler: Any, runtime_kwargs: dict[str, Any]) -> dict[str, Any]:
        # One outstanding dispatch per runner. Await completion before issuing
        # the next shard or letting the periodic loop start another generation.
        get_status = getattr(scheduler, "get_dispatch_status", None)

        async def drain_pending():
            if self._pending_batch_dispatch is None:
                return None
            if not callable(get_status):
                raise RuntimeError("Cannot verify pending dispatch completion")
            while True:
                state = await get_status(self._pending_batch_dispatch)
                if state is None:
                    raise RuntimeError("Pending dispatch status unavailable; refusing to enqueue more work")
                if state.get("dispatch_id") != self._pending_batch_dispatch:
                    raise RuntimeError("Pending dispatch identity mismatch; refusing to enqueue more work")
                status = str(state.get("status") or "").lower()
                if status in {"success", "skipped", "failed", "partial"}:
                    self._pending_batch_dispatch = None
                    return state
                if status not in {"queued", "running"}:
                    raise RuntimeError("Pending dispatch status unknown; refusing to enqueue more work")
                await asyncio.sleep(1)

        await drain_pending()
        codes = list(self.target_codes)
        default_universe = self.dispatch_default_universe
        if self.dispatch_default_universe and not codes:
            db_provider = runtime_kwargs.get("db_provider")
            db = db_provider() if callable(db_provider) else None
            list_universe = getattr(db, "list_stock_universe", None)
            if callable(list_universe):
                rows = await list_universe(limit=int(self.dispatch_default_universe_limit or 500), offset=0)
                codes = [
                    str(row.get("code") or row.get("stock_code") or "").split(".", 1)[0]
                    for row in rows
                    if str(row.get("code") or row.get("stock_code") or "").strip()
                ]
            if not codes:
                reason = "default_universe_empty" if callable(list_universe) else "default_universe_unavailable"
                return {
                    "status": "skipped", "technical_success": False, "product_success": False,
                    "product_reason": reason, "run_ids": [], "dispatches": [],
                    "summary": {
                        "dispatch_count": 0, "default_universe_dispatch": True, "skip_reason": reason,
                        "default_universe_code_count": 0 if callable(list_universe) else None,
                        "coverage_complete": False,
                    },
                }
        # Scheduler target normalization is a candidate-scoped 40-code contract.
        # Shard the universe BEFORE dispatch so all requested codes are covered,
        # rather than silently truncating a 200-code universe to its first 40.
        shard_size = min(self.dispatch_shard_size or 40, 40)
        chunks = [codes[index : index + shard_size] for index in range(0, len(codes), shard_size)] or [[]]
        results = []
        for chunk in chunks:
            try:
                result = await scheduler.dispatch_run(
                    None, execution_mode=self.execution_mode, target_codes=chunk,
                )
            except Exception as exc:
                return summarize_dispatches(chunks, results, default_universe=default_universe, error=exc)
            if str(result.get("status") or "").lower() in {"queued", "running"} and callable(get_status):
                dispatch_id = str(result.get("dispatch_id") or "").strip()
                if not dispatch_id:
                    raise RuntimeError("Queued dispatch has no identity; refusing further shards")
                self._pending_batch_dispatch = dispatch_id
                result = await drain_pending()
            results.append(result)
            if str(result.get("status") or "").lower() not in {"success", "queued", "success_observe_only"}:
                break
        return summarize_dispatches(chunks, results, default_universe=default_universe)

    async def run(self) -> None:
        while True:
            try:
                result = await self.run_once()
            except asyncio.CancelledError as exc:
                await self._mark_active_dispatch_failed(exc)
                self._run_count += 1
                self._failure_count += 1
                return
            except Exception as exc:
                await self._mark_active_dispatch_failed(exc)
                self._run_count += 1
                self._failure_count += 1
                if self.run_once_mode:
                    return
            else:
                self._run_count += 1
                status = str(result.get("status") or "").lower()
                if result.get("success"):
                    self._success_count += 1
                elif status.startswith("partial"):
                    self._partial_count += 1
                else:
                    self._failure_count += 1
            if self.run_once_mode:
                return
            await asyncio.sleep(self.interval_sec)

    async def run_forever(self) -> None:
        while True:
            try:
                result = await self.run_once()
                print(json.dumps(result, ensure_ascii=False, default=_json_default), flush=True)
            except asyncio.CancelledError as exc:
                await self._mark_active_dispatch_failed(exc)
                raise
            except Exception as exc:
                await self._mark_active_dispatch_failed(exc)
                print(
                    json.dumps(
                        {
                            "status": "failed",
                            "error": str(exc),
                            "error_type": exc.__class__.__name__,
                            "ts": _timestamp(),
                        },
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                    flush=True,
                )
            await asyncio.sleep(self.interval_sec)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run AIASK Strategy Factory.")
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Validate configuration without running a cycle.")
    parser.add_argument("--json", action="store_true", help="Print run result as JSON.")
    parser.add_argument("--interval", type=int, default=None, help="Loop interval seconds when not using --once.")
    parser.add_argument("--codes", nargs="*", default=None, help="Optional target stock codes.")
    parser.add_argument("--execution-mode", default=None, help="Strategy Factory execution mode override.")
    parser.add_argument("--dispatch-run", action="store_true", help="Queue via scheduler.dispatch_run instead of direct run_once.")
    parser.add_argument("--parallel-full-cycles", action="store_true", help="Allow bounded parallel full-cycle dispatches.")
    parser.add_argument("--dispatch-concurrency", type=int, default=None, help="Dispatch concurrency limit.")
    parser.add_argument("--dispatch-shard-size", type=int, default=None, help="Accepted for supervisor compatibility.")
    parser.add_argument("--dispatch-default-universe", action="store_true", help="Load target codes from stocks table.")
    parser.add_argument("--dispatch-default-universe-limit", type=int, default=None, help="Max default-universe codes.")
    return parser.parse_args(argv)


async def _run_async(args: argparse.Namespace) -> int:
    _configure_runtime_env()
    _apply_dispatch_env(args)
    target_codes = list(args.codes or [])
    use_default_universe = args.dispatch_default_universe and not target_codes
    if use_default_universe:
        target_codes = _load_default_universe(args.dispatch_default_universe_limit)
    if args.dispatch_shard_size is not None:
        os.environ["STRATEGY_FACTORY_DISPATCH_SHARD_SIZE"] = str(args.dispatch_shard_size)

    if args.dry_run:
        payload = {
            "status": "dry_run",
            "db_path": str(_resolve_db_path()),
            "db_exists": _resolve_db_path().exists(),
            "execution_mode": args.execution_mode or os.getenv("STRATEGY_FACTORY_EXECUTION_MODE"),
            "dispatch_run": bool(args.dispatch_run),
            "parallel_full_cycles": bool(args.parallel_full_cycles),
            "dispatch_concurrency": args.dispatch_concurrency,
            "target_code_count": len(target_codes),
            "interval_sec": _resolve_runner_interval_sec(args.interval),
            "live_trading_enabled": os.getenv("LIVE_TRADING_ENABLED"),
            "broker_allow_write": os.getenv("BROKER_ALLOW_WRITE"),
        }
        from strategy_factory.api.runner_result import write_runner_result

        write_runner_result("strategy_factory", payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
        return 0 if payload["db_exists"] else 1

    runner = StrategyFactoryRunner(
        interval_sec=args.interval,
        execution_mode=args.execution_mode,
        target_codes=target_codes,
        dispatch_run=args.dispatch_run,
        dispatch_shard_size=args.dispatch_shard_size,
        dispatch_default_universe=use_default_universe,
        dispatch_default_universe_limit=args.dispatch_default_universe_limit,
    )
    if args.once:
        try:
            result = await runner.run_once()
        finally:
            await runner.aclose()
        from strategy_factory.api.runner_result import write_runner_result

        write_runner_result("strategy_factory", result)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, default=_json_default), flush=True)
        else:
            print(
                f"{_timestamp()} StrategyFactory run_once status={result.get('status')} "
                f"run_ids={result.get('run_ids')} technical_success={result.get('technical_success')} "
                f"product_success={result.get('product_success')} reason={result.get('product_reason')}",
                flush=True,
            )
        status = str(result.get("status") or "").lower()
        return 0 if status in {
            "success", "success_observe_only", "success_no_submission", "success_no_strategy",
            "partial", "partial_infra", "partial_llm", "degraded", "blocked", "skipped",
        } else 1

    try:
        await runner.run_forever()
    finally:
        await runner.aclose()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    require_runtime()
    try:
        return run_with_db_cleanup(_run_async(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
