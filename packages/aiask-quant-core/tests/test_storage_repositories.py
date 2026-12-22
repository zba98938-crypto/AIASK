"""Core storage works with no factory owner or market service installed."""

from datetime import date

import pytest

from aiask_quant_core.storage import SQLiteAdapter


@pytest.mark.asyncio
async def test_core_repositories_work_without_factory(tmp_path):
    db = SQLiteAdapter(tmp_path / "core.sqlite")
    try:
        await db.save_factor_ic("factor", "20", date(2026, 1, 1), 0.0)
        assert (await db.market.get_factor_ic_history("factor"))[0]["ic_value"] == 0.0
        await db.vector.save_vector_collection({"collection_name": "only", "vector_dim": 3})
        assert (await db.get_vector_collection("only"))["vector_dim"] == 3
        await db.paper_ledger.save_paper_account({"id": "zero", "current_capital": 0})
        assert (await db.get_paper_account("zero"))["current_capital"] == 0
        assert not hasattr(db.market, "save_strategy")
        assert not hasattr(db.paper_ledger, "get_klines")
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_headline_services_are_injected_per_adapter(tmp_path):
    from aiask_quant_core.storage import StorageContext

    for label in ("negative", "positive"):
        context = StorageContext(headline_sentiment_classifier=lambda headline: label)
        db = SQLiteAdapter(tmp_path / f"{label}.sqlite", storage_context=context)
        try:
            assert await db.save_market_headline_labels("000001", "news", [{"title": "样本"}]) == 1
            assert await db.fetchval("SELECT label FROM market_headline_labels") == label
        finally:
            await db.close()


@pytest.mark.asyncio
async def test_inner_failure_cannot_auto_commit_following_writes(tmp_path):
    db = SQLiteAdapter(tmp_path / "atomic.sqlite")
    try:
        async with db.acquire() as conn:
            await conn.execute("CREATE TABLE fixture(value TEXT)")
            with pytest.raises(RuntimeError, match="abort"):
                async with conn.transaction():
                    await conn.execute("INSERT INTO fixture VALUES ('before')")
                    with pytest.raises(ValueError):
                        async with conn.transaction():
                            await conn.execute("INSERT INTO fixture VALUES ('inner')")
                            raise ValueError()
                    await conn.execute("INSERT INTO fixture VALUES ('after')")
                    raise RuntimeError("abort")
            assert await conn.fetch("SELECT value FROM fixture") == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_market_documents_store_injected_embeddings_on_the_same_handle(tmp_path):
    from aiask_quant_core.storage import StorageContext

    class LocalEmbeddings:
        def is_enabled(self):
            return True

        async def embed_text(self, text):
            return [0.0, 1.0, 0.0]

    db = SQLiteAdapter(
        tmp_path / "embedded.sqlite",
        storage_context=StorageContext(text_embedding_service_factory=LocalEmbeddings),
    )
    try:
        async with db.acquire() as conn:
            with pytest.raises(RuntimeError, match="abort"):
                async with conn.transaction():
                    report = await db.save_market_documents(
                        "600000", "notice", [{"doc_uid": "fixture", "title": "Notice", "body": "Company results"}],
                    )
                    assert report["vector_status"] == "ready", report
                    assert report["embedded_chunks"] == report["chunks"] == 1
                    profiles = await db.vector.list_vector_profiles(stock_code="600000")
                    assert profiles[0]["embedding"] == [0.0, 1.0, 0.0]
                    raise RuntimeError("abort")
            assert await conn.fetchval("SELECT count(*) FROM market_documents") == 0
            assert await db.vector.list_vector_profiles(stock_code="600000") == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_ledger_borrowed_connection_has_no_commit_boundary(tmp_path):
    from aiask_quant_core.storage import PaperLedgerRepository

    db = SQLiteAdapter(tmp_path / "borrowed.sqlite")
    try:
        async with db.acquire() as conn:
            ledger = PaperLedgerRepository.for_connection(conn)
            async with ledger.acquire() as borrowed:
                assert borrowed is conn
            with pytest.raises(RuntimeError, match="abort"):
                async with conn.transaction():
                    await ledger.save_paper_account({"id": "local", "current_capital": 0.0})
                    await ledger.save_paper_nav({"account_id": "local", "nav_date": "2026-04-10"})
                    assert len(await db.get_paper_nav_rows("local")) == 1
                    raise RuntimeError("abort")
        assert await db.get_paper_account("local") is None
        assert await db.get_paper_nav_rows("local") == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_standalone_adapter_never_claims_a_foreign_schema(tmp_path, monkeypatch):
    from aiask_quant_core.storage.sqlite import repository, schema_providers, schema_strategy

    monkeypatch.setattr(schema_providers, "_registry", {})
    monkeypatch.setattr(schema_providers, "_sources", {})
    monkeypatch.setattr(repository, "_provider", None)
    db = SQLiteAdapter(tmp_path / "standalone.sqlite")
    try:
        await db.initialize()
        assert not hasattr(db, "save_strategy")
        assert not hasattr(db, "factory")
        assert not await db.fetchval("SELECT 1 FROM sqlite_schema WHERE name='strategies'")
        assert not await db.fetchval("SELECT 1 FROM mcp_schema_migrations WHERE namespace='strategy_runtime'")
        assert schema_strategy.schema_owner() is None
    finally:
        await db.close()
