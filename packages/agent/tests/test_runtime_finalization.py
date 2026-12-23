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
            for acknowledgment in (cancel.json(), stop.json()):
                assert acknowledgment["object"] == "run"
                assert acknowledgment["run_id"] == result.run_id
                assert acknowledgment["status"] == "cancelled"
                assert acknowledgment["event"]["event"] == "run.cancelled"
                assert acknowledgment["event"]["data"]["reason"] == "api_request"
            assert [e["event"] for e in during].count("run.cancel_requested") == 1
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


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["on_session_start", "prepare", "complete", "on_session_end", "on_session_finalize"])
@pytest.mark.parametrize("pending_request", [False, True])
async def test_task_cancellation_commits_before_propagating(tmp_path, monkeypatch, stage, pending_request) -> None:
    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "test-control")
    store = AgentSessionStore(tmp_path / "state.sqlite3")
    async with AgentRuntime(session_store=store, model_client=MockModelClient()) as runtime:
        reached = asyncio.Event()
        blocker = asyncio.Event()
        observed = {}

        async def waiting(*args, **kwargs):
            if "response" in kwargs:
                observed["response_id"] = kwargs["response"]["response_id"]
            reached.set()
            await blocker.wait()

        target = {"prepare": runtime.context_manager, "complete": runtime.model_client}.get(stage, runtime.plugin_manager)
        monkeypatch.setattr(target, stage, waiting)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(runtime=runtime)),
            base_url="http://localhost",
            headers={"Authorization": "Bearer test-control"},
        ) as http:
            task = asyncio.create_task(runtime.run([{"role": "user", "content": "hello"}], user_id="user"))
            try:
                await asyncio.wait_for(reached.wait(), timeout=3)
                run_id = store.list_runs(limit=1)[0]["run_id"]
                if pending_request:
                    await http.post(f"/v1/runs/{run_id}/stop")
                assert not any(e["event"] in TERMINAL_EVENTS for e in store.list_run_events(run_id))
                task.cancel("cancel during " + stage)
                with pytest.raises(asyncio.CancelledError, match="cancel during " + stage):
                    await task
                assert task.cancelled()
                run = store.get_run(run_id)
                assert run["status"] == "cancelled"
                payload = run["payload"]
                assert payload["status"] == "cancelled"
                assert payload["cancelled_at"] > 0
                assert payload["user_id"] == "user"
                assert payload["response_id"] == observed.get("response_id", payload["response_id"])
                assert store.get_response(payload["response_id"]) == payload
                replay = await http.post(f"/v1/runs/{run_id}/cancel")
                assert replay.json()["status"] == "cancelled"
                assert replay.json()["event"]["event"] == "run.cancelled"
                for events in (store.list_run_events(run_id), payload["events"], payload["audit_events"]):
                    assert [e["event"] for e in events if e["event"] in TERMINAL_EVENTS] == ["run.cancelled"]
                    assert events[-1]["event"] == "run.cancelled"
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["plan", "prepare"])
@pytest.mark.parametrize("cancelled", [False, True])
async def test_preparation_failure_commits_one_response_before_propagating(tmp_path, monkeypatch, stage, cancelled):
    from unittest.mock import AsyncMock, Mock

    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    store = AgentSessionStore(tmp_path / "state.sqlite3")
    async with AgentRuntime(session_store=store, model_client=MockModelClient()) as runtime:
        original = asyncio.CancelledError("prepare cancelled") if cancelled else ValueError("prepare failed")
        finalize = Mock(wraps=store.finalize_run)
        monkeypatch.setattr(store, "finalize_run", finalize)
        if stage == "plan":
            monkeypatch.setattr(runtime.planner, "plan", Mock(side_effect=original))
        else:
            monkeypatch.setattr(runtime.context_manager, "prepare", AsyncMock(side_effect=original))
        model = AsyncMock()
        monkeypatch.setattr(runtime.model_client, "complete", model)
        with pytest.raises(type(original)) as caught:
            await runtime.run([{"role": "user", "content": "hello"}], user_id="user")
        assert caught.value is original
        model.assert_not_called()
        finalize.assert_called_once()
        run = store.list_runs(limit=1)[0]
        payload = run["payload"]
        assert run["status"] == payload["status"] == ("cancelled" if cancelled else "failed")
        assert payload["user_id"] == "user"
        assert store.get_response(payload["response_id"]) == payload
        for events in (store.list_run_events(run["run_id"]), payload["events"], payload["audit_events"]):
            assert [e["event"] for e in events if e["event"] in TERMINAL_EVENTS] == [f"run.{payload['status']}"]
        if not cancelled:
            assert payload["events"][-1]["data"]["error"] == "prepare failed"
