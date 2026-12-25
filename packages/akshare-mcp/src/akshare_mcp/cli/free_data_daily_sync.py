"""Free-data daily sync for the Hermes AIASK integration copy.

Uses only free/public sources that work without paid API keys:

1. Sina daily K-lines for a stock universe
2. Sina index K-lines (via DataSourceManager Sina fallback)
3. Industry fund-flow snapshot (AKShare stock_fund_flow_industry)
4. North-bound fund history (AKShare, best-effort)
5. Local factor IC computation (batch_compute_factors)

Then prints DataCollector completeness so operators can see which free
sources are green before running Strategy Factory.

Usage:
    python -m akshare_mcp.cli.free_data_daily_sync
    python -m akshare_mcp.cli.free_data_daily_sync --codes 600519,000001,000858
    python -m akshare_mcp.cli.free_data_daily_sync --skip-ic --skip-north
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from aiask_quant_core.runtime_paths import resolve_sqlite_path as default_sqlite_path, runtime_path


def _configure_env() -> Path:
    for relative in ("data/db", "logs", "tmp", "cache"):
        runtime_path(relative).mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    # Prefer direct public endpoints; system proxy on this host often breaks Eastmoney.
    # Exception: when FREE_DATA_DAILY_TRUST_ENV is set, the machine's only egress
    # IS the proxy (sandboxed terminals), so keep it for both this script's
    # sessions and the library code that honors env proxies.
    if os.getenv("FREE_DATA_DAILY_TRUST_ENV", "").strip().lower() not in {"1", "true", "yes", "on"}:
        for key in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "http_proxy",
            "https_proxy",
            "ALL_PROXY",
            "all_proxy",
        ):
            os.environ.pop(key, None)
    db_path = default_sqlite_path()
    os.environ.setdefault("AIASK_SQLITE_PATH", str(db_path))
    os.environ.setdefault("AKSHARE_MCP_SQLITE_PATH", str(db_path))
    return db_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    from ..services.market_data_sync.daily import DEFAULT_CODES, KLINE_FETCHERS

    parser = argparse.ArgumentParser(description="Free public data daily sync for AIASK")
    parser.add_argument(
        "--codes",
        default="",
        help="Comma-separated stock codes; overrides --universe",
    )
    parser.add_argument(
        "--universe",
        choices=("auto", "full", "db", "default"),
        default="auto",
        help=(
            "Which stock universe to sync when --codes is not given. "
            "'auto' uses the stocks table when it already covers the market, "
            "otherwise enumerates every A-share from Sina; 'full' always "
            "enumerates; 'db' reads the stocks table; 'default' is the legacy "
            f"{len(DEFAULT_CODES)}-code representative list"
        ),
    )
    parser.add_argument("--limit", type=int, default=0, help="Cap the universe size (0 = no cap)")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="Concurrent kline fetches against Sina (default 1, the documented rate-safe value)",
    )
    parser.add_argument("--skip-stocks", action="store_true")
    parser.add_argument("--skip-index", action="store_true")
    parser.add_argument("--skip-sector", action="store_true")
    parser.add_argument("--skip-north", action="store_true")
    parser.add_argument("--skip-ic", action="store_true")
    parser.add_argument("--skip-factor-pool", action="store_true")
    parser.add_argument("--with-evidence", action="store_true",
                        help="Seed multi-day free signals, snapshots, forward returns, paper path")
    parser.add_argument("--evidence-history-days", type=int, default=30)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--append-only", action="store_true", help="Audit and append closed stock bars; never rewrite historical dates")
    parser.add_argument("--channels", nargs="+", choices=tuple(KLINE_FETCHERS), help="Explicit provider priority, recorded in per-symbol evidence")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    from aiask_quant_core.storage import run_with_db_cleanup
    from ..services.market_data_sync import daily

    db_path = _configure_env()
    from ..runtime import configure_local_strategy_factory_runtime

    configure_local_strategy_factory_runtime()
    report = run_with_db_cleanup(daily.run(args, db_path=db_path))
    codes = report["codes"]
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        print("=== AIASK free data daily sync ===")
        print(f"sqlite: {db_path}")
        print(f"codes: {len(codes)}")
        for name, payload in report["steps"].items():
            print(f"- {name}: {json.dumps(payload, ensure_ascii=False, default=str)[:240]}")
        print("collector:")
        print(json.dumps(report["collector"], ensure_ascii=False, indent=2, default=str))
        missing = report["collector"].get("missing_sources") or []
        if missing:
            print(f"STILL MISSING: {missing}")
            return 2
        print("ALL COLLECTOR SOURCES GREEN (completion_ratio="
              f"{report['collector'].get('completion_ratio')})")
    if args.append_only and any(item.get("error") or item.get("empty") for item in report["steps"].get("stock_klines", {}).values()):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
