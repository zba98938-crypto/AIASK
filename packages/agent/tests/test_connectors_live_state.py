from __future__ import annotations

from fastapi.testclient import TestClient

from aiask_agent import AgentRuntime, AgentSessionStore, gateway_daemon
from aiask_agent.models.client import MockModelClient
from aiask_agent.server import create_app


def test_all_connector_routes_reflect_live_changes(tmp_path, monkeypatch) -> None:
    class FakeDaemon:
        state = "running"

        def __init__(self, **kwargs):
            pass

        async def start(self):
            pass

        async def stop(self):
            pass

        def status(self):
            return {"state": "running", "listeners": {"telegram": {"state": self.state, "message_count": 7}}}

    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIASK_GATEWAY_DAEMON_ENABLED", "1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-placeholder")
    monkeypatch.setenv("AIASK_AGENT_ENABLE_HERMES_FULL", "1")
    monkeypatch.setenv("AIASK_AGENT_CONTROL_TOKEN", "test-control")
    monkeypatch.setattr(gateway_daemon, "GatewayDaemon", FakeDaemon)
    runtime = AgentRuntime(session_store=AgentSessionStore(tmp_path / "state.sqlite3"), model_client=MockModelClient())
    with TestClient(create_app(runtime=runtime), headers={"Authorization": "Bearer test-control"}) as http:
        for state, connected in (("running", True), ("stopped", False)):
            FakeDaemon.state = state
            rows = http.get("/v1/connectors").json()["data"]
            telegram = next(row for row in rows if row["id"] == "platform:telegram")
            detail = http.get("/v1/connectors/platform/telegram").json()["data"]
            check = http.post("/v1/connectors/platform/telegram/test").json()["data"]
            summary = http.get("/v1/connectors/summary").json()["data"]
            assert telegram["connected"] is detail["connected"] is check["connected"] is connected
            assert telegram["status"] == detail["status"] == check["status"]
            assert telegram["metadata"]["message_count"] == detail["metadata"]["message_count"] == 7
            assert summary["connected"] == sum(row["connected"] for row in rows)
