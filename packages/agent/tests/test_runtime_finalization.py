"""Cancellation and finalization through the Agent's in-process HTTP API."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from aiask_agent import AgentRuntime, AgentSessionStore
from aiask_agent.models.client import MockModelClient
from aiask_agent.server import create_app

TERMINAL_EVENTS = {"run.completed", "run.failed", "run.cancelled"}


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["complete", "on_session_end", "on_session_finalize"])
async def test_cancelled_run_has_one_terminal_result_after_hooks(tmp_path, monkeypatch, stage) -> None:
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "test-control")
    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    store = AgentSessionStore(tmp_path / "state.sqlite3")
    client = MockModelClient()
    async with AgentRuntime(session_store=store, model_client=client) as runtime:
        app = create_app(runtime=runtime)
        target = client if stage == "complete" else runtime.plugin_manager
        original = getattr(target, stage)
        observations = []

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost",
            headers={"Authorization": "Bearer test-control"},
        ) as http:
            async def interrupt(**kwargs):
                run_id = store.list_runs(limit=1)[0]["run_id"]
                before = store.list_run_events(run_id)
                cancel = await http.post(f"/v1/runs/{run_id}/cancel")
                stop = await http.post(f"/v1/runs/{run_id}/stop")
                observations.append((before, cancel, stop, store.list_run_events(run_id)))
                await asyncio.sleep(0)
                return await original(**kwargs)

            monkeypatch.setattr(target, stage, interrupt)
            result = await runtime.run([{"role": "user", "content": "hello"}])
            before, cancel, stop, during = observations[0]
            assert cancel.status_code == stop.status_code == 200
            assert cancel.json()["status"] == "cancelling"
            assert cancel.json()["event"]["event"] == "run.cancel_requested"
            assert not any(e["event"] in TERMINAL_EVENTS for e in before + during)
            assert cancel.json()["event"]["id"] == stop.json()["event"]["id"]
            assert result.status == "cancelled"
            replay = await http.post(f"/v1/runs/{result.run_id}/cancel")
            assert replay.json()["status"] == "cancelled"
            run = store.get_run(result.run_id)
            response = store.get_response(result.response_id)
            assert run["status"] == run["payload"]["status"] == response["status"] == result.status
            assert run["payload"]["cancelled_at"] == response["cancelled_at"]
            for events in (
                store.list_run_events(result.run_id),
                result.events,
                result.audit_events,
                response["events"],
                run["payload"]["audit_events"],
            ):
                assert [e["event"] for e in events if e["event"] in TERMINAL_EVENTS] == ["run.cancelled"]
                assert events[-1]["event"] == "run.cancelled"


@pytest.mark.asyncio
async def test_late_cancel_keeps_completed_run_and_repeated_queued_cancel_is_idempotent(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "test-control")
    store = AgentSessionStore(tmp_path / "state.sqlite3")
    async with AgentRuntime(session_store=store, model_client=MockModelClient()) as runtime:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(runtime=runtime)),
            base_url="http://localhost",
            headers={"Authorization": "Bearer test-control"},
        ) as http:
            result = await runtime.run([{"role": "user", "content": "hello"}])
            prior = store.get_run(result.run_id)
            late = await http.post(f"/v1/runs/{result.run_id}/stop")
            assert late.json()["status"] == "completed"
            assert store.get_run(result.run_id) == prior
            assert [e["event"] for e in store.list_run_events(result.run_id) if e["event"] in TERMINAL_EVENTS] == ["run.completed"]
            queued = store.create_run(result.session_id)
            first = await http.post(f"/v1/runs/{queued}/stop")
            again = await http.post(f"/v1/runs/{queued}/cancel")
            assert first.json()["event"] == again.json()["event"]
            assert [e["event"] for e in store.list_run_events(queued)] == ["run.cancelled"]


def test_finalize_transaction_rolls_back_events_and_response_and_can_retry(tmp_path, monkeypatch) -> None:
    store = AgentSessionStore(tmp_path / "state.sqlite3")
    sid = store.create_session()
    run_id = store.create_run(sid, running=True)
    payload = {
        "session_id": sid, "run_id": run_id, "response_id": "response",
        "status": "completed", "events": [], "audit_events": [],
    }
    write = store._write_response

    def interrupted_write(*args):
        write(*args)
        raise RuntimeError("interrupted write")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(store, "_write_response", interrupted_write)
            with pytest.raises(RuntimeError, match="interrupted write"):
                store.finalize_run(payload)
        assert store.get_run(run_id)["status"] == "running"
        assert store.get_response("response") is None
        assert store.list_run_events(run_id) == []
        committed = store.finalize_run(payload)
        assert len(committed["events"]) == 1
        assert store.finalize_run(payload) == committed
        assert len(store.list_run_events(run_id)) == 1
    finally:
        store.close()
