#!/usr/bin/env python3
"""Standalone FactorScheduler sidecar.

The four-factory supervisor owns the factory runtimes; FactorScheduler is a
separate provider service (daily at 18:00) and is not embedded in the MCP host
anymore.  Running it here keeps factor_values/factor_ic_history fresh without
starting a full MCP server.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s %(filename)s:%(lineno)d: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


async def _run(*, once: bool = False) -> int:
    from ..env_loader import load_mcp_env
    from ..services.factor_scheduler import FactorScheduler

    load_mcp_env(override=False)
    from ..runtime import configure_local_strategy_factory_runtime

    configure_local_strategy_factory_runtime()
    scheduler = FactorScheduler()
    loop = asyncio.get_running_loop()
    installed = []
    try:
        if once:
            result = await scheduler.run_once()
            print(json.dumps(result, ensure_ascii=False, default=str))
            return 1 if result.get("status") in {"error", "failed"} else 0

        stop = asyncio.Event()
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, stop.set)
            except NotImplementedError:  # pragma: no cover - Windows
                continue
            installed.append(signum)
        scheduler.start()
        print(f"FactorScheduler sidecar started; daily run at {scheduler.run_time}", flush=True)
        await stop.wait()
        return 0
    finally:
        for signum in installed:
            loop.remove_signal_handler(signum)
        await scheduler.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one factor batch, then exit")
    mode.add_argument("--daemon", action="store_true", help="Run each day at the configured time (default)")
    args = parser.parse_args(argv)
    from aiask_quant_core.storage import run_with_db_cleanup

    _setup_logging()
    return run_with_db_cleanup(_run(once=args.once))


if __name__ == "__main__":
    raise SystemExit(main())
