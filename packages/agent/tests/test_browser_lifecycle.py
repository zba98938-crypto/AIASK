"""Exercise the browser resource lifecycle without starting real Playwright or Chromium."""
from __future__ import annotations

import asyncio
import sys
from types import ModuleType, SimpleNamespace

import pytest

from aiask_agent import AgentRuntime, AgentSessionStore
from aiask_agent.control_context import internal_control_context
from aiask_agent.models.client import MockModelClient
from aiask_agent.runtime.factories import FullRuntimeManager


@pytest.fixture
def browser(tmp_path, monkeypatch):
    monkeypatch.setenv("AIASK_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIASK_AGENT_ENABLE_GENERAL_TOOLS", "1")
    monkeypatch.setenv("AIASK_AGENT_TOOLSET", "general_full")
    monkeypatch.setenv("AIASK_AGENT_WORKSPACE_ROOTS", str(tmp_path))
    events = []
    fake = SimpleNamespace(events=events, fail=None, cancel=None)

    def step(name):
        events.append(name)
        if fake.fail == name:
            raise RuntimeError(name)
        if fake.cancel == name:
            raise asyncio.CancelledError

    class Protocol:
        async def send(self, method, params):
            step("send")
            return {}

        async def detach(self):
            step("detach")

    class Page:
        url = "about:blank"

        @property
        def context(self):
            return self

        def on(self, event, callback):
            step("listen")

        async def new_cdp_session(self, page):
            step("cdp")
            return Protocol()

        async def title(self):
            return "blank"

        async def screenshot(self, **kwargs):
            return b"fake"

        async def close(self):
            step("page.close")

    class Browser:
        async def new_page(self):
            step("new_page")
            return Page()

        async def close(self):
            step("browser.close")

    class Playwright:
        async def start(self):
            step("start")
            await asyncio.sleep(0)
            return self

        @property
        def chromium(self):
            return self

        async def launch(self, **kwargs):
            step("launch")
            return Browser()

        async def stop(self):
            step("stop")

    api = ModuleType("playwright.async_api")
    api.async_playwright = Playwright
    monkeypatch.setitem(sys.modules, "playwright.async_api", api)
    return fake


def _runtime(tmp_path):
    return AgentRuntime(session_store=AgentSessionStore(tmp_path / "state.sqlite3"), model_client=MockModelClient())


async def _vision(runtime):
    return await runtime.tool_registry.call_tool("agent_browser_vision", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("failure, closed", [
    ("launch", ["stop"]),
    ("new_page", ["browser.close", "stop"]),
    ("listen", ["page.close", "browser.close", "stop"]),
])
async def test_partial_browser_start_unwinds_and_can_retry(tmp_path, browser, failure, closed) -> None:
    async with _runtime(tmp_path) as runtime:
        browser.fail = failure
        assert (await _vision(runtime))["success"] is False
        assert browser.events[-len(closed):] == closed
        browser.fail = None
        assert (await _vision(runtime))["success"] is True
    assert browser.events[-3:] == ["page.close", "browser.close", "stop"]
    assert browser.events.count("stop") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "send"])
async def test_cdp_detaches_after_success_and_failure(tmp_path, browser, failure) -> None:
    async with _runtime(tmp_path) as runtime:
        browser.fail = failure
        with internal_control_context("test"):
            payload = await runtime.tool_registry.call_tool("agent_browser_cdp", {"method": "Page.getFrameTree"})
        assert payload["success"] is (failure is None)
        assert browser.events[-3:] == ["cdp", "send", "detach"]


@pytest.mark.asyncio
async def test_concurrent_first_use_registry_refresh_and_shutdown(tmp_path, browser) -> None:
    runtime = _runtime(tmp_path)
    async with runtime:
        results = await asyncio.gather(_vision(runtime), _vision(runtime))
        assert all(item["success"] for item in results)
        assert browser.events.count("launch") == 1
        previous = runtime.tool_registry
        await runtime.refresh_tool_registry()
        assert browser.events[-3:] == ["page.close", "browser.close", "stop"]
        assert not (await previous.call_tool("agent_browser_vision", {}))["success"]
        assert (await _vision(runtime))["success"]
    await runtime.aclose()
    assert browser.events.count("page.close") == browser.events.count("browser.close") == browser.events.count("stop") == 2


@pytest.mark.asyncio
async def test_reset_and_shutdown_release_each_borrowed_runtime(tmp_path, browser) -> None:
    async with _runtime(tmp_path) as runtime:
        manager = FullRuntimeManager(runtime)
        assert (await _vision(runtime))["success"]
        assert (await _vision(manager.build()))["success"]
        manager.reset()
        assert manager.current() is None
        assert (await _vision(manager.build()))["success"]
        await manager.aclose()
        assert browser.events.count("stop") == 2
        assert (await _vision(runtime))["success"]
        assert browser.events.count("launch") == 3
    assert browser.events.count("stop") == 3


@pytest.mark.asyncio
async def test_close_failure_still_stops_driver_and_shared_owners(tmp_path, browser, monkeypatch) -> None:
    runtime = _runtime(tmp_path)
    assert (await _vision(runtime))["success"]
    browser.fail = "page.close"

    async def close_client():
        browser.events.append("model.close")

    close_store = runtime.session_store.close

    def close_session_store():
        close_store()
        browser.events.append("store.close")

    monkeypatch.setattr(runtime.model_client, "aclose", close_client, raising=False)
    monkeypatch.setattr(runtime.session_store, "close", close_session_store)
    with pytest.raises(RuntimeError, match="page.close"):
        await runtime.aclose()
    assert browser.events[-5:] == ["page.close", "browser.close", "stop", "model.close", "store.close"]


@pytest.mark.asyncio
async def test_failed_startup_then_immediate_shutdown_waits_for_reset(tmp_path, browser) -> None:
    async with _runtime(tmp_path) as runtime:
        manager = FullRuntimeManager(runtime)
        full = manager.build()
        browser.fail = "new_page"
        assert not (await _vision(full))["success"]
        browser.fail = None
        assert (await _vision(full))["success"]
        manager.reset()
        await manager.aclose()
        assert browser.events.count("stop") == 2
        assert browser.events.count("browser.close") == 2
        assert browser.events.count("page.close") == 1


def test_synchronous_reset_and_shutdown_release_browser_once(tmp_path, browser) -> None:
    runtime = _runtime(tmp_path)
    manager = FullRuntimeManager(runtime)
    try:
        assert asyncio.run(_vision(manager.build()))["success"]
        manager.reset()
        manager.close()
        assert browser.events[-3:] == ["page.close", "browser.close", "stop"]
        assert browser.events.count("stop") == 1
    finally:
        runtime.close()


@pytest.mark.asyncio
async def test_cancellation_unwinds_partial_startup_and_cdp(tmp_path, browser) -> None:
    async with _runtime(tmp_path) as runtime:
        browser.cancel = "new_page"
        with pytest.raises(asyncio.CancelledError):
            await _vision(runtime)
        assert browser.events[-2:] == ["browser.close", "stop"]
        browser.cancel = "send"
        with internal_control_context("test"), pytest.raises(asyncio.CancelledError):
            await runtime.tool_registry.call_tool("agent_browser_cdp", {"method": "Page.getFrameTree"})
        assert browser.events[-2:] == ["send", "detach"]
    assert browser.events.count("stop") == 2


@pytest.mark.asyncio
async def test_model_replacement_and_immediate_close_await_retired_registries(tmp_path, browser) -> None:
    async with _runtime(tmp_path) as runtime:
        manager = FullRuntimeManager(runtime)
        first = manager.build()
        assert (await _vision(first))["success"]
        runtime.model_client = MockModelClient()
        second = manager.build()
        assert first is not second
        assert (await _vision(second))["success"]
        await manager.aclose()
        assert browser.events.count("stop") == 2
        assert (await _vision(runtime))["success"]
        runtime.refresh_tool_registry()
        runtime.close()
    assert browser.events.count("stop") == 3
