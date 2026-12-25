#!/usr/bin/env python3
"""Incubation Factory standalone runner."""

from __future__ import annotations

import argparse

from aiask_quant_core.storage import run_with_db_cleanup
import json
import logging
from datetime import time as dt_time

from aiask_quant_core.runtime_paths import runtime_path

from ._bootstrap import (
    bootstrap_runtime,
    configure_stdio_utf8,
    ensure_runtime_dirs,
    load_provider_env,
)


def _load_project_env() -> None:
    load_provider_env(override=False)


def _setup_logging(verbose: bool = False) -> None:
    ensure_runtime_dirs()
    log_path = runtime_path("logs", "incubation_factory", "incubation_factory.log")
    log_path.parent.mkdir(parents=True, exist_ok=True)

    level = logging.DEBUG if verbose else logging.INFO
    handlers = [
        logging.FileHandler(log_path, encoding="utf-8"),
        logging.StreamHandler(),
    ]

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s %(filename)s:%(lineno)d: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )

    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)


def _parse_time(value: str) -> dt_time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"invalid time format: {value}; expected HH:MM")
    try:
        hour, minute = int(parts[0]), int(parts[1])
        return dt_time(hour, minute)
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError(f"invalid time format: {value}") from exc


def _build_runtime(args: argparse.Namespace):
    from strategy_factory.runtime.default_bootstrap import (
        ensure_default_runtime_services,
    )
    from strategy_factory.runtime.incubation import build_incubation_runtime

    ensure_default_runtime_services()
    return build_incubation_runtime(
        run_time=_parse_time(args.run_time),
        dry_run=args.dry_run,
    )


async def _run_once(args: argparse.Namespace) -> None:
    runtime = _build_runtime(args)
    result = await runtime.run_once()

    from strategy_factory.api.runner_result import write_runner_result

    write_runner_result("incubation", result)
    print("\n" + "=" * 60)
    print("Incubation Factory Result")
    print("=" * 60)

    status = result.get("status", "unknown")
    print(f"status: {status}")
    print(f"elapsed: {result.get('elapsed_seconds', 0):.1f}s")

    if status == "completed":
        intake = result.get("intake", {})
        verification = result.get("verification", {})
        pipeline = result.get("pipeline", {})
        report = result.get("report", {})

        print(f"\naccepted: {intake.get('accepted', 0)}")
        print(f"verified: {verification.get('verified', 0)}")
        print(f"metrics_recorded: {verification.get('metrics_recorded', 0)}")
        print(f"auto_promoted: {pipeline.get('auto_promoted', 0)}")
        print(f"stage_counts: {pipeline.get('stage_counts', {})}")

        hit_rate = report.get("overall_hit_rate")
        skill_lcb = report.get("overall_skill_lcb")
        if hit_rate is not None:
            print(f"\noverall_hit_rate: {hit_rate * 100:.2f}%")
        if skill_lcb is not None:
            print(f"overall_skill_lcb: {skill_lcb:.4f}")
    elif status == "failed":
        print(f"error: {result.get('error', 'unknown')}")

    print("=" * 60)

    if args.json:
        print("\nfull_json:")
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


async def _run_daemon(args: argparse.Namespace) -> None:
    runtime = _build_runtime(args)
    interval = int(getattr(args, "interval", 0) or 0)
    print(
        f"Incubation Factory daemon started (run_time={args.run_time}, interval_sec={interval}, dry_run={args.dry_run})"
    )
    print("Press Ctrl+C to stop")

    try:
        await runtime.run_daemon(interval_sec=interval)
    except KeyboardInterrupt:
        print("\nIncubation Factory daemon stopped")


async def _show_status(_args: argparse.Namespace) -> None:
    from aiask_quant_core.storage import get_db

    from strategy_factory.runtime.default_bootstrap import (
        ensure_default_runtime_services,
    )

    ensure_default_runtime_services()

    db = get_db()
    await db.initialize()

    print("Incubation Factory Status")
    print("=" * 60)

    try:
        incubating = await db.list_strategies("incubating", limit=500)
        print(f"incubating_strategies: {len(incubating)}")
    except Exception as exc:
        print(f"query_failed: {exc}")

    if hasattr(db, "list_strategy_domain_events"):
        try:
            events = await db.list_strategy_domain_events(
                event_type="incubation_factory.heartbeat",
                limit=1,
            )
            if events:
                payload = dict((events[0] or {}).get("payload") or {})
                print(f"last_heartbeat: {payload.get('timestamp', 'unknown')}")
                print(f"run_count: {payload.get('run_count', 0)}")
                print(f"error_count: {payload.get('error_count', 0)}")
            else:
                print("last_heartbeat: none")
        except Exception:
            print("last_heartbeat: query_failed")

        try:
            reports = await db.list_strategy_domain_events(
                event_type="incubation_factory.hit_rate_report_generated",
                limit=1,
            )
            if reports:
                report_payload = dict((reports[0] or {}).get("payload") or {})
                overall = dict(
                    (report_payload.get("hit_rate_dashboard") or {}).get("overall") or {}
                )
                print(f"last_hit_rate_report: {report_payload.get('report_date', 'unknown')}")
                print(f"overall_hit_rate: {float(overall.get('hit_rate') or 0) * 100:.2f}%")
                print(f"overall_skill_lcb: {overall.get('avg_skill_lcb', 0):.4f}")
                print(f"total_signals: {overall.get('total_signals', 0)}")
            else:
                print("last_hit_rate_report: none")
        except Exception:
            print("last_hit_rate_report: query_failed")

    print("=" * 60)


async def _manual_once() -> None:
    print("=" * 80)
    print("手动运行孵化工厂 - run_once")
    print("=" * 80)

    from strategy_factory.runtime.default_bootstrap import (
        ensure_default_runtime_services,
    )
    from strategy_factory.runtime.incubation import build_incubation_runtime

    ensure_default_runtime_services()
    runtime = build_incubation_runtime()
    result = await runtime.run_once()

    print("\n执行结果:")
    print("-" * 80)
    for key, value in result.items():
        print(f"  {key}: {value}")

    print("\n" + "=" * 80)
    print("执行完成")
    print("=" * 80)



def run_manual_once() -> None:
    bootstrap_runtime()
    run_with_db_cleanup(_manual_once())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Incubation Factory standalone runner",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="daemon mode",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run without persistence side effects where supported",
    )
    parser.add_argument(
        "--run-time",
        default="18:30",
        help="daily daemon run time in HH:MM format",
    )
    parser.add_argument(
        "--interval", type=int, default=0,
        help="daemon: run immediately, then wait this many seconds after each cycle; 0 keeps daily scheduling",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="show current incubation status",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the full run_once payload as JSON",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="enable verbose logging",
    )

    parser.add_argument("--manual-once", action="store_true", help="run one manual incubation cycle")
    args = parser.parse_args(argv)
    if args.manual_once:
        if args.daemon or args.status or args.dry_run or args.json or args.interval or args.run_time != "18:30":
            parser.error("--manual-once cannot be combined with scheduling, status, dry-run or JSON options")
        configure_stdio_utf8()
        run_manual_once()
        return 0
    if args.interval < 0:
        parser.error("--interval must be non-negative")
    configure_stdio_utf8()
    bootstrap_runtime()
    _load_project_env()
    _setup_logging(verbose=args.verbose)

    if args.status:
        run_with_db_cleanup(_show_status(args))
    elif args.daemon:
        run_with_db_cleanup(_run_daemon(args))
    else:
        run_with_db_cleanup(_run_once(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
