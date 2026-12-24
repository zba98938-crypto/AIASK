"""Factor-research context and market text refresh."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ._audit import _format_error, _normalize_codes, _table_counts

logger = logging.getLogger("audit_sync_factor_context_data")

@dataclass
class Options:
    codes: str = ""
    scope_sources: str = "explicit,representative,active_pool,factory_targets"
    active_pool_limit: int = 12
    task_run_limit: int = 50
    news_days: int = 30
    notice_days: int = 30
    item_limit: int = 10
    full: bool = False


# 默认 representative codes —— 与 core_market 保持一致
DEFAULT_REPRESENTATIVE_CODES: list[str] = [
    "600519", "601318", "600036", "000001", "000651",
    "300750", "002594", "601012",
]


def _normalize_scope(raw: Any) -> set[str]:
    items = str(raw or "").replace(";", ",").split(",")
    return {item.strip().lower() for item in items if item.strip()}


def _dispatch_target_codes(rows: list[Any], *, limit: int) -> list[str]:
    """Extract, validate and deduplicate target codes from dispatch rows.

    SQLite adapters may return mappings or positional rows. A malformed JSON
    payload is an input error, not an empty target set.
    """
    candidates: list[str] = []
    for row in rows:
        if isinstance(row, dict):
            value = row.get("codes")
        elif hasattr(row, "keys"):
            value = row["codes"] if "codes" in row.keys() else None
        else:
            value = row[0] if row else None
        if value in (None, ""):
            continue
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError("dispatch target_codes contains invalid JSON") from exc
        if isinstance(value, dict):
            value = value.get("target_codes")
        if value is None:
            continue
        if not isinstance(value, (list, tuple, set)):
            raise ValueError("dispatch target_codes must be a JSON array")
        candidates.extend(_normalize_codes(value))

    return list(dict.fromkeys(candidates))[: max(1, int(limit or 12))]


async def _resolve_factory_target_codes(active_pool_limit: int) -> list[str]:
    """Pull recently-active strategy/factory targets; raise on read failures."""
    try:
        from akshare_mcp.storage import get_db
        db = get_db()
    except Exception as exc:
        raise RuntimeError(f"factory target database unavailable: {type(exc).__name__}") from exc
    # `strategy_factory_runs` has no `metadata` column, and even the fields it does
    # have are compacted: its `stages` keeps only
    # `"requested_target_codes": {"storage_mode": "dropped_large_payload"}`, so the
    # codes are deliberately not there either. The dispatch table is where they
    # survive. The old query raised `no such column: metadata` on every call and the
    # handler swallowed it, leaving `candidates` empty — so this audit silently had
    # nothing to audit and reported nothing about it.
    queries = [
        (
            # `$1`, not `?`: the async adapter binds `$n`, while the plain sqlite3
            # connections the sync scripts use bind `?`. Passing the wrong one does
            # not raise a syntax error — it reports "uses 1, and there are 0
            # supplied", which reads like a caller mistake about argument count.
            "SELECT DISTINCT json_extract(metadata,'$.target_codes') AS codes "
            "FROM strategy_factory_dispatches "
            "ORDER BY requested_at DESC LIMIT $1",
            (max(1, int(active_pool_limit or 12)),),
        ),
    ]
    async with db.acquire() as conn:
        sql, params = queries[0]
        try:
            rows = await conn.fetch(sql, *params)
        except Exception as exc:
            raise RuntimeError(f"factory target dispatch read failed: {type(exc).__name__}") from exc
    return _dispatch_target_codes(rows, limit=active_pool_limit)


async def _resolve_codes(args: Options) -> tuple[list[str], list[str]]:
    explicit = _normalize_codes(getattr(args, "codes", ""))
    scope = _normalize_scope(getattr(args, "scope_sources", "") or
                             "explicit,representative,active_pool,factory_targets")
    out: list[str] = []
    seen: set[str] = set()
    resolution_failures: list[str] = []
    factory_target_read_failed = False

    def _extend(items: list[str]) -> None:
        for code in items:
            if code in seen:
                continue
            seen.add(code)
            out.append(code)

    if "explicit" in scope and explicit:
        _extend(explicit)
    if "representative" in scope:
        _extend(DEFAULT_REPRESENTATIVE_CODES)
    if {"active_pool", "factory_targets"} & scope:
        try:
            factory_codes = await _resolve_factory_target_codes(
                int(getattr(args, "active_pool_limit", 12) or 12)
            )
            _extend(factory_codes)
            if factory_codes:
                logger.info("factory targets resolved: status=targets_found count=%d", len(factory_codes))
            else:
                logger.info("factory targets resolved: status=no_targets")
        except Exception as exc:
            factory_target_read_failed = True
            logger.warning("factory_targets resolution failed: status=read_failed error=%s", exc)

    if not out and explicit:
        _extend(explicit)
    if not out:
        _extend(DEFAULT_REPRESENTATIVE_CODES)
    if factory_target_read_failed:
        fallback_sources: list[str] = []
        if any(code in seen for code in explicit):
            fallback_sources.append("explicit")
        if any(code in seen for code in DEFAULT_REPRESENTATIVE_CODES):
            fallback_sources.append("representative")
        fallback_source = ",".join(fallback_sources) or "none"
        logger.warning(
            "factory_targets resolution degraded=true fallback_source=%s code_count=%d",
            fallback_source,
            len(out),
        )
        resolution_failures.append(_format_error(
            task_type="target_resolution",
            reason="factory_targets_read_failed",
            fallback_source=fallback_source,
            code_count=len(out),
        ))
    return out, resolution_failures


async def _ingest_market_text(args: Options, codes: list[str]) -> dict[str, Any]:
    """Run the public market text ingest pipeline (news / notice / research).

    The full pipeline calls Eastmoney via blocking ``requests.get`` and easily
    blocks the event loop for 60–90s — well beyond the warmup runner's 45s
    budget. In ``warmup_mode`` we therefore run a content-presence check only:
    we report current ``market_documents`` coverage and recommend the
    ``market_text_source_ingest`` scheduled task (or this script with
    ``--full``) for a real refresh.
    """
    from akshare_mcp.services.market_text_source_ingest import run_market_text_source_ingest
    from akshare_mcp.storage import get_db

    db = get_db()
    item_limit = int(getattr(args, "item_limit", 10) or 10)
    warmup_mode = bool(getattr(args, "warmup_mode", False))

    if warmup_mode:
        # Probe-only: surface current coverage without touching the network.
        async with db.acquire() as conn:
            news_docs = await conn.fetchval(
                "SELECT COUNT(*) FROM market_documents WHERE doc_type = 'news'"
            ) or 0
            notice_docs = await conn.fetchval(
                "SELECT COUNT(*) FROM market_documents WHERE doc_type = 'notice'"
            ) or 0
            research_docs = await conn.fetchval(
                "SELECT COUNT(*) FROM market_documents WHERE doc_type = 'research'"
            ) or 0
        return {
            "mode": "warmup_probe",
            "fetched": {},
            "saved": {},
            "snapshots": [],
            "errors": [],
            "totals": {
                "news_docs": int(news_docs),
                "notice_docs": int(notice_docs),
                "research_docs": int(research_docs),
            },
            "quality_flags": ["warmup_probe_only"],
            "note": "Use --full or schedule task_type=market_text_source_ingest for a real refresh.",
        }

    return await run_market_text_source_ingest(
        db,
        stock_codes=codes,
        doc_types=["news", "notice", "research"],
        news_limit=max(item_limit * 5, 30),
        notice_limit=max(item_limit * 8, 40),
        notice_days=int(getattr(args, "notice_days", 30) or 30),
        code_notice_limit=item_limit,
        code_notice_code_limit=max(len(codes), 10),
        research_code_limit=max(len(codes), 10),
        research_per_code=item_limit,
        chunk_size=1000,
        overlap=120,
        version="v1",
        embed=True,
        build_snapshot=True,
        activate_snapshot=True,
        allow_network=True,
        dry_run=False,
    )


async def _refresh_stock_fund_flow(codes: list[str]) -> dict[str, Any]:
    """Refresh stock_fund_flow via TdxSyncService when local TDX is available."""
    if not codes:
        return {"updated": 0, "skipped": "no_codes"}
    try:
        from akshare_mcp.services.tdx_sync_service import TdxSyncService
        from akshare_mcp.storage import get_db
    except Exception as exc:
        return {"updated": 0, "error": f"import_failed:{exc}"}
    svc = TdxSyncService(universe=codes)
    db = get_db()
    try:
        return await svc._sync_stock_fund_flow(db)
    except Exception as exc:
        logger.warning("sync_stock_fund_flow failed: %s", exc)
        return {"updated": 0, "error": f"{type(exc).__name__}: {exc}"}


async def run(args: Options, *, emit: Callable[[str], None] = print) -> int:
    started = datetime.now()
    # Only a standalone CLI invocation may opt into a full refresh.
    full_mode = bool(getattr(args, "full", False))
    warmup_mode = bool(getattr(args, "warmup_mode", not full_mode))
    args.warmup_mode = warmup_mode
    logger.info(
        "[audit_sync_factor_context_data] start mode=%s scope_sources=%s news_days=%s notice_days=%s item_limit=%s",
        "warmup" if warmup_mode else "full",
        getattr(args, "scope_sources", None),
        getattr(args, "news_days", None),
        getattr(args, "notice_days", None),
        getattr(args, "item_limit", None),
    )

    failures: list[str] = []

    codes, resolution_failures = await _resolve_codes(args)
    failures.extend(resolution_failures)
    emit(f"[factor_context] resolved {len(codes)} codes (sample={codes[:3]})")

    # Hard ceiling on the network-bound ingest path. Warmup callers expect us
    # to finish well under 45s; a slow Eastmoney fetch shouldn't block the rest.
    ingest_budget_sec = float(
        os.getenv("AUDIT_SYNC_FACTOR_CONTEXT_INGEST_BUDGET_SEC",
                  "30" if warmup_mode else "1500")
        or (30.0 if warmup_mode else 1500.0)
    )

    # 1) market text ingest (news / notice / research)
    ingest_started = datetime.now()
    try:
        ingest_result = await asyncio.wait_for(
            _ingest_market_text(args, codes),
            timeout=ingest_budget_sec,
        )
        fetched = ingest_result.get("fetched") or {}
        saved = ingest_result.get("saved") or {}
        errors = ingest_result.get("errors") or []
        ingest_elapsed = (datetime.now() - ingest_started).total_seconds()
        emit(
            f"[factor_context] market_text fetched={fetched} saved_keys={list(saved.keys())} "
            f"errors={len(errors)} elapsed={ingest_elapsed:.1f}s"
        )
        for err in errors[:5]:
            emit(f"  - text-ingest error: {err}")
        if errors and not saved:
            failures.append(_format_error(
                task_type="factor_context",
                reason="market_text_no_saved_with_errors",
                error_count=len(errors),
                first_error=str(errors[0])[:200] if errors else "",
                mode="warmup" if warmup_mode else "full",
            ))
    except asyncio.TimeoutError:
        # In warmup mode this is a soft failure — we don't want to block the
        # factory cycle just because the public news endpoint is slow.
        ingest_elapsed = (datetime.now() - ingest_started).total_seconds()
        msg = _format_error(
            task_type="factor_context",
            reason="market_text_budget_exceeded",
            budget_sec=f"{ingest_budget_sec:g}",
            elapsed_sec=f"{ingest_elapsed:.1f}",
            mode="warmup" if warmup_mode else "full",
        )
        emit(f"[factor_context] {msg} (soft-fail)")
        if not warmup_mode:
            failures.append(msg)
    except Exception as exc:
        logger.exception("market_text_source_ingest failed")
        ingest_elapsed = (datetime.now() - ingest_started).total_seconds()
        msg = _format_error(
            task_type="factor_context",
            reason="market_text_exception",
            exception_type=type(exc).__name__,
            detail=str(exc),
            elapsed_sec=f"{ingest_elapsed:.1f}",
            mode="warmup" if warmup_mode else "full",
        )
        emit(f"[factor_context] {msg}")
        failures.append(msg)

    # 2) stock fund flow refresh (best-effort)
    try:
        ff = await _refresh_stock_fund_flow(codes)
        if ff.get("error"):
            emit(f"[factor_context] stock_fund_flow soft-fail: {ff.get('error')}")
        else:
            emit(f"[factor_context] stock_fund_flow: {ff}")
    except Exception as exc:
        logger.warning("stock_fund_flow refresh failed: %s", exc)
        emit(f"[factor_context] stock_fund_flow soft-fail: {exc}")

    counts = await _table_counts([
        "market_documents",
        "market_doc_chunks",
        "vector_documents",
        "vector_collections",
        "stock_fund_flow",
    ])
    emit("[factor_context] table counts:")
    for tbl, cnt in counts.items():
        emit(f"  - {tbl:<28} {cnt:>10}")

    elapsed = (datetime.now() - started).total_seconds()
    emit(f"[factor_context] done in {elapsed:.1f}s, failures={len(failures)}")
    return 0 if not failures else 1
