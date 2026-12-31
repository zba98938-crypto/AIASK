import pytest
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.application.scheduling.frozen_batch import enqueue_batch
from strategy_factory.contracts.evidence import digest
from strategy_factory.contracts.release_pause import PAUSE_KEY, pause, resume


@pytest.mark.asyncio
async def test_pause_across_connections_and_restart(tmp_path):
    path = tmp_path / "queue.db"
    a, b = SQLiteAdapter(path=path), SQLiteAdapter(path=path)
    await a.initialize()
    await b.initialize()
    try:
        await b.save_strategy(dict(id="s", status="incubating"))
        for key in ("running", "waiting"):
            await b.create_strategy_factory_dispatch(
                dict(dispatch_id=key, status="queued")
            )
        await b.update_strategy_factory_dispatch(
            "running", status="running", expected_status="queued"
        )
        run = await b.request_factory_run(
            dict(factory="strategy", idempotency_key="one")
        )
        marker = await pause(a, "reconcile")
        with pytest.raises(RuntimeError, match="drain_required"):
            await resume(b, marker)
        with pytest.raises(RuntimeError, match="release_paused"):
            await pause(b, "again")
        with pytest.raises(ValueError, match="reserved_pause_key"):
            await b.save_scheduler_state(dict(state_key=PAUSE_KEY))
        await a.close()
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.create_strategy_factory_dispatch(dict(dispatch_id="new"))
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.update_strategy_factory_dispatch(
                "waiting", status="running", expected_status="queued"
            )
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.request_factory_run(dict(factory="strategy", idempotency_key="two"))
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.claim_factory_run(run["run_id"], owner_id="worker")
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.update_strategy_status("s", "listed")
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.save_strategy(dict(id="other", status="listed"))
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.save_strategy_promotion_review(
                dict(strategy_id="s", status="approved")
            )
        plan = dict(
            session="2026-10-08",
            frozen_at="2026-10-07T07:00Z",
            cutoff="2026-10-08T08:00Z",
            tasks={"event": "market_event_ingest"},
            codes=["600000"],
            sources={},
            batches={"batch": {"frozen": ["600000"]}},
            incidents={},
        )
        with pytest.raises(RuntimeError, match="release_paused"):
            await enqueue_batch(b, plan, digest(plan), "batch", "2026-10-08T07:00Z")
        assert (
            await b.update_strategy_factory_dispatch(
                "running", status="success", expected_status="running"
            )
        )["status"] == "success"
        assert (await b.get_strategy("s"))["status"] == "incubating"
        assert await b.get_strategy_factory_dispatch("frozen") is None
        assert (await b.get_strategy_factory_dispatch("waiting"))["status"] == "queued"
        async with b.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM factory_run_locks") == 0
        await b.close()
        b = SQLiteAdapter(path=path)
        await b.initialize()
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.update_strategy_factory_dispatch("waiting", status="running")
        await resume(b, marker)
        newer = await pause(b, "reconcile")
        with pytest.raises(RuntimeError, match="stale_pause"):
            await resume(b, marker)
        with pytest.raises(RuntimeError, match="release_paused"):
            await b.claim_factory_run(run["run_id"], owner_id="worker")
        await resume(b, newer)
        assert (await b.claim_factory_run(run["run_id"], owner_id="worker"))[
            "status"
        ] == "running"
        assert (
            await b.update_strategy_factory_dispatch(
                "waiting", status="running", expected_status="queued"
            )
        )["status"] == "running"
    finally:
        await b.close()
        await a.close()
