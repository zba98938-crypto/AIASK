from __future__ import annotations

import asyncio

from akshare_mcp.services.market_event_recovery import fetch_required_sources_with_recovery
from akshare_mcp.storage import close_db, get_db


def _configure_db(tmp_path, monkeypatch) -> None:
    db_path = str(tmp_path / "event-recovery.sqlite3")
    monkeypatch.setenv("AKSHARE_MCP_SQLITE_PATH", db_path)
    monkeypatch.setenv("AIASK_SQLITE_PATH", db_path)


def test_required_source_failure_is_blocked_and_recovery_keeps_original_window(tmp_path, monkeypatch):
    _configure_db(tmp_path, monkeypatch)

    async def _run() -> None:
        db = get_db()
        try:
            await db.initialize()
            calls: list[tuple[str, str, str]] = []

            def fetch(start: str, end: str, provider: str):
                calls.append((provider, start, end))
                if len(calls) == 1:
                    return {
                        "items": [{"doc_uid": "partial-1"}],
                        "sources": {provider: {"status": "degraded", "fetched": 1, "reason": "timeout"}},
                    }
                return {
                    "items": [{"doc_uid": "recovered-1"}],
                    "sources": {provider: {"status": "ok", "fetched": 1, "degraded": False}},
                }

            first = await fetch_required_sources_with_recovery(
                db,
                fetch,
                start_iso="2026-12-01",
                end_iso="2026-12-08",
                required_sources=["cninfo", "sse"],
                source_retry_budget=0,
                now_iso="2026-12-08T00:00:00+00:00",
            )
            assert first["status"] == "blocked"
            assert first["coverage"] == {"required": 2, "available": 0, "missing": ["cninfo", "sse"]}
            assert first["cursor"]["active_window"]["start_iso"] == "2026-12-01"
            assert calls == [("cninfo", "2026-12-01", "2026-12-08")]

            recovered = await fetch_required_sources_with_recovery(
                db,
                fetch,
                start_iso="2026-12-02",
                end_iso="2026-12-09",
                required_sources=["cninfo", "sse"],
                source_retry_budget=0,
                now_iso="2026-12-09T00:00:00+00:00",
            )
            assert recovered["status"] == "recovered"
            assert recovered["recovered_window"] == {"start_iso": "2026-12-01", "end_iso": "2026-12-08"}
            assert calls[1:] == [
                ("cninfo", "2026-12-01", "2026-12-08"),
                ("sse", "2026-12-01", "2026-12-08"),
            ]
            assert recovered["coverage"] == {"required": 2, "available": 2, "missing": []}
            assert recovered["items"][0]["doc_uid"] == "recovered-1"

            async with db.acquire() as conn:
                state = await conn.fetchrow(
                    "SELECT payload_json FROM strategy_factory_scheduler_state WHERE state_key = $1",
                    "market_event_ingest.source_recovery.v1",
                )
            assert state is not None
            assert '"active_window":null' in state["payload_json"].replace(" ", "")
        finally:
            await close_db()

    asyncio.run(_run())


def test_source_quota_exhaustion_does_not_count_as_available(tmp_path, monkeypatch):
    _configure_db(tmp_path, monkeypatch)

    async def _run() -> None:
        db = get_db()
        try:
            await db.initialize()

            def fetch(start: str, end: str, provider: str):
                return {
                    "items": [{"doc_uid": "quota-partial"}],
                    "sources": {
                        provider: {
                            "status": "ok",
                            "fetched": 1,
                            "degraded": False,
                            "quota_exhausted": True,
                        }
                    },
                }

            result = await fetch_required_sources_with_recovery(
                db,
                fetch,
                start_iso="2026-12-01",
                end_iso="2026-12-08",
                required_sources=["cninfo"],
                source_retry_budget=0,
                now_iso="2026-12-08T00:00:00+00:00",
            )
            assert result["status"] == "blocked"
            assert result["coverage"] == {"required": 1, "available": 0, "missing": ["cninfo"]}
            assert result["source_status"]["cninfo"]["quota_exhausted"] is True
        finally:
            await close_db()

    asyncio.run(_run())


def test_recovery_preserves_original_denominator_after_config_change(tmp_path, monkeypatch):
    _configure_db(tmp_path, monkeypatch)

    async def run():
        db = get_db()
        try:
            await db.initialize()
            calls = []

            def fetch(start, end, provider):
                calls.append((provider, start, end))
                status = "degraded" if len(calls) == 2 else "ok"
                return {"items": [{"doc_uid": provider}], "sources": {provider: {"status": status, "fetched": 1}}}

            async def collect(sources, end):
                return await fetch_required_sources_with_recovery(
                    db, fetch, start_iso="2026-12-01", end_iso=end, required_sources=sources, source_retry_budget=0,
                )

            first = await collect(["cninfo", "sse", "szse"], "2026-12-08")
            assert first["coverage"] == {"required": 3, "available": 1, "missing": ["sse", "szse"]}
            result = await collect(["sse"], "2026-12-09")
            assert result["status"] == "recovered"
            assert result["coverage"] == {"required": 3, "available": 3, "missing": []}
            assert calls[2:] == [(name, "2026-12-01", "2026-12-08") for name in ("cninfo", "sse", "szse")]
            assert [row["doc_uid"] for row in result["items"]] == ["cninfo", "sse", "szse"]
        finally:
            await close_db()

    asyncio.run(run())


def test_ingest_runtime_blocks_then_recovers_original_scope(tmp_path, monkeypatch):
    from akshare_mcp.services import market_text_source_ingest as ingest
    from strategy_factory.cli.run_market_event_ingest import _compact_round_summary

    _configure_db(tmp_path, monkeypatch)
    calls = []

    def fetch(first, last, *, providers, **kwargs):
        name = providers[0]
        calls.append((name, first, last))
        status = "degraded" if name == "sse" and len(calls) <= 3 else "ok"
        return {"items": [], "sources": {name: {"status": status, "fetched": 0}}}

    monkeypatch.setattr(ingest, "fetch_official_market_event_documents", fetch)
    monkeypatch.setattr(ingest.MarketEventIngestSupport, "_fetch_notice_head", staticmethod(lambda *args: []))

    async def run():
        db = get_db()
        try:
            await db.initialize()
            async def collect(days):
                return await ingest.run_market_text_source_ingest(
                    db, stock_codes=["600000"], doc_types=["notice"], notice_days=days,
                    notice_limit=0, code_notice_limit=0, embed=False, build_snapshot=False,
                )
            failed = await collect(8)
            assert failed["status"] == "blocked"
            assert failed["strategy_factory_bridge"] == {}
            assert _compact_round_summary(failed)["degraded_sources"] == ["sse"]
            recovered = await collect(2)
            assert recovered["source_recovery"]["status"] == "recovered"
            assert calls[3:] == calls[:2]
            assert _compact_round_summary(recovered)["source_coverage"] == {"required": 2, "available": 2, "missing": []}
            assert (await collect(2))["source_recovery"]["status"] == "ok"
        finally:
            await close_db()

    asyncio.run(run())


def test_write_interruption_replays_frozen_notice_after_restart(tmp_path, monkeypatch):
    import pytest
    from akshare_mcp.services import market_text_source_ingest as ingest
    from akshare_mcp.services.market_event_recovery import _load_state, _STATE_KEY

    _configure_db(tmp_path, monkeypatch)
    calls = []
    key = _STATE_KEY + ":000001"
    first = "2026-06-06T12:00:00+00:00"
    notice = dict(doc_uid="cninfo:1225000001", original_id="1225000001", stock_code="000001",
                  title="000001 signs major order contract", content="Official disclosure for a new signed order contract.",
                  source="cninfo", source_tier="tier_a", provider="cninfo", published_at="2026-06-06",
                  first_retrieved_at=first, evidence_time="2026-06-06", reliability_score=0.92,
                  url="https://static.cninfo.com.cn/finalpage/2026-06-06/1225000001.PDF")

    def fetch(start, end, **kwargs):
        calls.append((start, end))
        return {"items": [notice.copy()], "sources": {"cninfo": {"status": "ok", "fetched": 1}}}

    async def interrupt(*args):
        raise RuntimeError("injected_normalization_failure")

    monkeypatch.setattr(ingest, "fetch_official_market_event_documents", fetch)
    monkeypatch.setattr(ingest.MarketEventIngestSupport, "_fetch_notice_head", staticmethod(lambda *args: []))

    async def collect(db, days):
        return await ingest.run_market_text_source_ingest(
            db, stock_codes=["000001"], doc_types=["notice"], notice_days=days,
            notice_limit=0, code_notice_limit=0, embed=False, build_snapshot=False,
        )

    async def run():
        db = get_db()
        try:
            await db.initialize()
            with monkeypatch.context() as patch:
                patch.setattr(ingest, "persist_normalized_events", interrupt)
                with pytest.raises(RuntimeError, match="injected_normalization_failure"):
                    await collect(db, 8)
            async with db.acquire() as conn:
                assert await conn.fetchval("SELECT COUNT(*) FROM market_documents") == 1
                assert await conn.fetchval("SELECT COUNT(*) FROM market_events_normalized") == 0
            await close_db()
            db = get_db()
            await db.initialize()
            state = await _load_state(db, key)
            assert state["pending_items"][0]["first_retrieved_at"] == first
            notice["first_retrieved_at"] = "2026-06-07T12:00:00+00:00"
            result = await collect(db, 2)
            assert result["source_recovery"]["replayed_write"] is True
            assert result["source_recovery"]["recovered_window"] == dict(start_iso=calls[0][0], end_iso=calls[0][1])
            assert len(calls) == 1
            async with db.acquire() as conn:
                assert await conn.fetchval("SELECT COUNT(*) FROM market_documents") == 1
                assert await conn.fetchval("SELECT COUNT(*) FROM market_events_normalized") == 1
                assert first in str(await conn.fetchrow("SELECT * FROM market_events_normalized"))
            state = await _load_state(db, key)
            assert state["active_window"] is None and "pending_items" not in state
        finally:
            await close_db()

    asyncio.run(run())


def test_pending_batch_survives_abrupt_worker_exit_and_rejects_corruption(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    import pytest
    from akshare_mcp.services.market_event_recovery import _load_state, _save_state

    _configure_db(tmp_path, monkeypatch)
    worker = """
import asyncio, os
from akshare_mcp.services.market_event_recovery import fetch_required_sources_with_recovery
from akshare_mcp.storage import get_db
async def run():
    db = get_db()
    await db.initialize()
    result = await fetch_required_sources_with_recovery(
        db, lambda *args: [{'doc_uid': 'cninfo:123'}], start_iso='2026-12-01',
        end_iso='2026-12-08', required_sources=['cninfo'], defer_ack=True,
    )
    assert result['pending_ack']
    os._exit(73)
asyncio.run(run())
"""
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(p) for p in sys.path))
    child = subprocess.run([sys.executable, '-B', '-c', worker], env=env, timeout=60)
    assert child.returncode == 73

    async def run():
        db = get_db()
        try:
            await db.initialize()
            async def recover():
                return await fetch_required_sources_with_recovery(
                    db, lambda *args: pytest.fail('unexpected re-fetch'), start_iso='2026-12-09',
                    end_iso='2026-12-10', required_sources=['cninfo'], defer_ack=True,
                )
            assert (await recover())['items'] == [{'doc_uid': 'cninfo:123'}]
            state = await _load_state(db)
            state['pending_items'][0]['doc_uid'] = 'cninfo:456'
            await _save_state(db, state)
            with pytest.raises(ValueError, match='invalid_pending_notice_digest'):
                await recover()
            del state['pending_items']
            await _save_state(db, state)
            with pytest.raises(ValueError, match='invalid_pending_notice_batch'):
                await recover()
            assert (await _load_state(db))['active_window']['pending_write'] is True
        finally:
            await close_db()

    asyncio.run(run())
