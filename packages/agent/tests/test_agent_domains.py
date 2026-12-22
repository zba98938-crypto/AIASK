"""Behavior at the public Agent import and application boundaries."""
from __future__ import annotations

import asyncio


def test_public_imports_share_one_runtime_client_and_store(tmp_path) -> None:
    import aiask_agent
    from aiask_agent.model_client import MockModelClient
    from aiask_agent.models.client import MockModelClient as Client
    from aiask_agent.runtime import AgentRunResult, AgentRuntime
    from aiask_agent.runtime.loop import AgentRuntime as Loop
    from aiask_agent.session_store import AgentSessionStore
    from aiask_agent.sessions.store import AgentSessionStore as Store

    assert aiask_agent.AgentRuntime is AgentRuntime is Loop
    assert aiask_agent.AgentSessionStore is AgentSessionStore is Store
    assert aiask_agent.AgentRunResult is AgentRunResult
    assert MockModelClient is Client
    store = Store(tmp_path / "state.sqlite3")
    runtime = Loop(session_store=store, model_client=MockModelClient())
    try:
        result = asyncio.run(runtime.run([{"role": "user", "content": "hello"}]))
        assert type(result) is AgentRunResult
        assert store.get_run(result.run_id)["status"] == result.status == "completed"
    finally:
        runtime.close()
