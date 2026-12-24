"""Core market-data coverage and TDX refresh."""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ._audit import _format_error, _normalize_codes, _table_counts

logger = logging.getLogger("audit_sync_core_market_data")

@dataclass
class Options:
    years: int = 1
    stock_codes: str = ""
    calendar_year: int = field(default_factory=lambda: datetime.now().year)
    north_days: int = 365
    margin_days: int = 90
    full: bool = False


# 默认补数股票池：沪深龙头 + 主要指数代表
DEFAULT_STOCK_CODES: list[str] = [
    "600519",  # 贵州茅台
    "601318",  # 中国平安
    "600036",  # 招商银行
    "000001",  # 平安银行
    "000651",  # 格力电器
    "300750",  # 宁德时代
    "002594",  # 比亚迪
    "601012",  # 隆基绿能
]

# 仅运行核心市场相关任务，跳过股票级别的重型任务以保持启动预热<5min
CORE_MARKET_TDX_TASKS = {
    "sync_index_klines",
    "sync_derived_factory_market_data",
    "sync_external_gap_data",
    "record_tdx_data_completeness",
}


def _resolve_universe(args: Options) -> list[str]:
    raw = getattr(args, "stock_codes", None)
    codes = _normalize_codes(raw)
    return codes or list(DEFAULT_STOCK_CODES)


async def _run_tdx_core_tasks(universe: list[str], *, warmup_mode: bool) -> dict[str, Any]:
    """Run only the index/north/margin/external-gap subset of TdxSyncService.

    In ``warmup_mode`` (the default for the runtime warmup path) this function
    forces ``ENABLE_EXTERNAL_GAP_FILL`` and ``TDX_ENABLE_EXTERNAL_GAP_FILL``
    to be treated as false, so the warmup never depends on a third-party
    network endpoint that could blow the 45s timeout. Standalone CLI users
    pass ``--full`` to opt back into external gap fill.
    """
    # Disable everything except the core-market subset, layered on top of any
    # user-provided ``TDX_SYNC_DISABLE``.
    from akshare_mcp.services.tdx_sync_service import TdxSyncService

    all_known = {
        "sync_trading_dates", "sync_stock_basic", "sync_quote_snapshots",
        "sync_index_klines", "sync_sector_basic", "sync_more_info",
        "sync_consensus", "sync_relation", "sync_gpjy_daily",
        "sync_bkjy_daily", "sync_scjy_daily", "sync_kzz_basic",
        "sync_ipo_events", "sync_divid_events", "sync_financial_pro",
        "sync_basic_financial", "sync_stock_fund_flow",
        "sync_derived_factory_market_data", "sync_external_gap_data",
        "record_tdx_data_completeness",
    }
    user_disabled = {
        t.strip() for t in os.environ.get("TDX_SYNC_DISABLE", "").split(",") if t.strip()
    }
    extra_disabled = (all_known - CORE_MARKET_TDX_TASKS) | user_disabled

    # Save and override env vars
    saved_env: dict[str, str | None] = {}

    def _override(name: str, value: str) -> None:
        saved_env[name] = os.environ.get(name)
        os.environ[name] = value

    _override("TDX_SYNC_DISABLE", ",".join(sorted(extra_disabled)))
    if warmup_mode:
        # Hard-off the external gap fill switch in warmup so a slow akshare
        # endpoint can't overrun the warmup runner's 45s timeout. Both env
        # var aliases must be neutralised — `external_gap_fill_enabled()`
        # accepts either.
        _override("ENABLE_EXTERNAL_GAP_FILL", "0")
        _override("TDX_ENABLE_EXTERNAL_GAP_FILL", "0")

    try:
        svc = TdxSyncService(universe=universe)
        return await svc.run_all()
    finally:
        for name, prev in saved_env.items():
            if prev is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = prev


async def run(args: Options, *, emit: Callable[[str], None] = print) -> int:
    started = datetime.now()
    # Only a standalone CLI invocation may opt into a full refresh.
    full_mode = bool(getattr(args, "full", False))
    warmup_mode = bool(getattr(args, "warmup_mode", not full_mode))
    args.warmup_mode = warmup_mode

    logger.info(
        "[audit_sync_core_market_data] start mode=%s years=%s calendar_year=%s north_days=%s margin_days=%s",
        "warmup" if warmup_mode else "full",
        getattr(args, "years", None),
        getattr(args, "calendar_year", None),
        getattr(args, "north_days", None),
        getattr(args, "margin_days", None),
    )

    universe = _resolve_universe(args)
    emit(f"[core_market] universe={len(universe)} codes (sample={universe[:3]})")

    failures: list[str] = []

    try:
        run_result = await _run_tdx_core_tasks(universe, warmup_mode=warmup_mode)
    except Exception as exc:
        logger.exception("TdxSyncService failed")
        msg = _format_error(
            task_type="core_market",
            reason="tdx_sync_service_exception",
            exception_type=type(exc).__name__,
            detail=str(exc),
            mode="warmup" if warmup_mode else "full",
        )
        emit(f"[core_market] {msg}")
        run_result = {"summary": {"ok": 0, "failed": 1, "skipped": 0, "total": 1},
                      "tasks": [{"task": "tdx_sync_service", "ok": False,
                                 "error": msg}]}
        failures.append(msg)

    summary = run_result.get("summary") or {}
    emit(
        f"[core_market] tdx tasks summary: "
        f"ok={summary.get('ok')} skipped={summary.get('skipped')} "
        f"failed={summary.get('failed')} total={summary.get('total')}"
    )
    for item in run_result.get("tasks") or []:
        name = item.get("task")
        if item.get("skipped"):
            continue
        if not item.get("ok"):
            err_msg = _format_error(
                task_type="core_market",
                reason=f"tdx_subtask_failed:{name}",
                detail=str(item.get("error") or "unknown"),
                mode="warmup" if warmup_mode else "full",
            )
            failures.append(err_msg)
            emit(f"  - FAIL {name}: {err_msg}")
        else:
            stats = item.get("stats") or {}
            elapsed = item.get("elapsed_sec", 0)
            emit(f"  - ok   {name:<36} {elapsed:>6.2f}s {stats}")

    counts = await _table_counts([
        "kline_1d",
        "north_fund_flow",
        "margin_market_flow",
        "margin_detail",
        "stock_quotes",
        "tdx_data_completeness",
    ])
    emit("[core_market] table counts:")
    for tbl, cnt in counts.items():
        emit(f"  - {tbl:<28} {cnt:>10}")

    elapsed = (datetime.now() - started).total_seconds()
    emit(f"[core_market] done in {elapsed:.1f}s, failures={len(failures)}")

    return 0 if not failures else 1
