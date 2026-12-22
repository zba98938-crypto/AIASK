from __future__ import annotations

import asyncio
import base64
import time
from contextlib import AsyncExitStack
from typing import Any

from ..control_context import control_context_active
from ..intents import ActionIntentStore, public_intent
from ..numeric import bounded_int

from .handlers import ManagedHandlers
from .workspace import _envelope, _truthy_env


def build_browser_handlers(
    *,
    intents: ActionIntentStore,
) -> ManagedHandlers:
    resources = AsyncExitStack()
    lifecycle = asyncio.Lock()
    console: list[dict[str, Any]] = []
    current_page: Any = None
    closed = False

    async def close_browser() -> None:
        nonlocal current_page, closed
        async with lifecycle:
            closed = True
            current_page = None
            console.clear()
            await resources.aclose()

    def _browser_action_intent_required(
        *,
        tool_name: str,
        action: str,
        arguments: dict[str, Any],
        target: str,
        rationale: str,
    ) -> dict[str, Any]:
        params = {
            key: value
            for key, value in dict(arguments or {}).items()
            if not str(key).startswith("_aiask_")
        }
        params["_created_by_agent_browser_tool"] = tool_name
        intent = intents.create(
            action=action,
            params=params,
            user_id=arguments.get("user_id"),
            rationale=str(arguments.get("rationale") or rationale),
            ttl_seconds=bounded_int(arguments.get("ttl_seconds"), default=86400, minimum=60, maximum=604800),
        )
        intent_id = str(intent.get("intent_id") or "")
        payload = _envelope(
            False,
            data={
                "required_tool": "agent_action_intent_get",
                "required_confirmation_endpoint": f"/intents/{intent_id}/confirm",
                "intent": public_intent(intent),
                "action_intent_required": True,
                "executed": False,
            },
            error="browser automation action requires ActionIntent confirmation",
            tool_name=tool_name,
            level="browser_state",
            target=target,
            idempotent=False,
        )
        payload["error_code"] = "ACTION_INTENT_REQUIRED"
        payload["meta"]["side_effect"]["confirmation_required"] = True
        payload["meta"]["action_intent_required"] = True
        return payload

    async def ensure_page() -> Any:
        nonlocal current_page
        async with lifecycle:
            if closed:
                raise RuntimeError("browser session has been closed")
            if current_page is not None:
                return current_page
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise RuntimeError("browser automation requires optional dependency: playwright") from exc
            # Transfer ownership only after the page and its listener are ready.
            async with AsyncExitStack() as startup:
                playwright = await async_playwright().start()
                startup.push_async_callback(playwright.stop)
                browser = await playwright.chromium.launch(headless=True)
                startup.push_async_callback(browser.close)
                page = await browser.new_page()
                startup.push_async_callback(page.close)
                page.on(
                    "console",
                    lambda msg: console.append(
                        {"type": msg.type, "text": msg.text, "timestamp": int(time.time() * 1000)}
                    ),
                )
                resources.push_async_callback(startup.pop_all().aclose)
                current_page = page
                return page

    async def browser_navigate(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_navigate"
        url = str(arguments.get("url") or "").strip()
        try:
            if not url:
                raise ValueError("url is required")
            if not control_context_active():
                return _browser_action_intent_required(
                    tool_name=tool,
                    action="browser.navigate",
                    arguments=arguments,
                    target=url,
                    rationale="Browser navigation requires ActionIntent confirmation.",
                )
            page = await ensure_page()
            response = await page.goto(url, wait_until="domcontentloaded")
            return _envelope(
                True,
                data={"url": page.url, "status": response.status if response else None, "title": await page.title()},
                tool_name=tool,
                level="browser_state",
                target=url,
                idempotent=False,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="browser_state", idempotent=False)

    async def browser_snapshot(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_snapshot"
        try:
            page = await ensure_page()
            return _envelope(
                True,
                data={"url": page.url, "title": await page.title(), "text": (await page.locator("body").inner_text())[:20000]},
                tool_name=tool,
                level="read_only",
                target=page.url,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def browser_click(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_click"
        try:
            selector = str(arguments.get("selector") or "").strip()
            if not selector:
                raise ValueError("selector is required")
            if not control_context_active():
                return _browser_action_intent_required(
                    tool_name=tool,
                    action="browser.click",
                    arguments=arguments,
                    target=selector,
                    rationale="Browser clicks require ActionIntent confirmation.",
                )
            page = await ensure_page()
            await page.locator(selector).first.click()
            return _envelope(
                True,
                data={"url": page.url, "selector": selector},
                tool_name=tool,
                level="browser_state",
                target=selector,
                idempotent=False,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="browser_state", idempotent=False)

    async def browser_type(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_type"
        try:
            selector = str(arguments.get("selector") or "").strip()
            text = str(arguments.get("text") or "")
            if not selector:
                raise ValueError("selector is required")
            if not control_context_active():
                return _browser_action_intent_required(
                    tool_name=tool,
                    action="browser.type",
                    arguments=arguments,
                    target=selector,
                    rationale="Browser text input requires ActionIntent confirmation.",
                )
            page = await ensure_page()
            await page.locator(selector).first.fill(text)
            return _envelope(
                True,
                data={"url": page.url, "selector": selector, "chars": len(text)},
                tool_name=tool,
                level="browser_state",
                target=selector,
                idempotent=False,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="browser_state", idempotent=False)

    async def browser_extract(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_extract"
        try:
            selector = str(arguments.get("selector") or "body").strip() or "body"
            page = await ensure_page()
            text = await page.locator(selector).first.inner_text()
            return _envelope(
                True,
                data={"url": page.url, "selector": selector, "text": text[:20000], "truncated": len(text) > 20000},
                tool_name=tool,
                level="read_only",
                target=selector,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def browser_scroll(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_scroll"
        try:
            amount = bounded_int(arguments.get("amount"), default=600, minimum=1, maximum=5000)
            direction = str(arguments.get("direction") or "down").lower()
            selector = str(arguments.get("selector") or "").strip()
            if not control_context_active():
                return _browser_action_intent_required(
                    tool_name=tool,
                    action="browser.scroll",
                    arguments=arguments,
                    target=selector or direction,
                    rationale="Browser scrolling requires ActionIntent confirmation.",
                )
            page = await ensure_page()
            dx = amount if direction == "right" else -amount if direction == "left" else 0
            dy = amount if direction == "down" else -amount if direction == "up" else 0
            if selector:
                await page.locator(selector).first.evaluate("(el, delta) => el.scrollBy(delta.x, delta.y)", {"x": dx, "y": dy})
            else:
                await page.mouse.wheel(dx, dy)
            return _envelope(True, data={"url": page.url, "direction": direction, "amount": amount}, tool_name=tool, level="browser_state", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="browser_state", idempotent=False)

    async def browser_back(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_back"
        try:
            if not control_context_active():
                return _browser_action_intent_required(
                    tool_name=tool,
                    action="browser.back",
                    arguments=arguments,
                    target="browser_history",
                    rationale="Browser history navigation requires ActionIntent confirmation.",
                )
            page = await ensure_page()
            response = await page.go_back(wait_until="domcontentloaded")
            return _envelope(True, data={"url": page.url, "status": response.status if response else None}, tool_name=tool, level="browser_state", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="browser_state", idempotent=False)

    async def browser_press(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_press"
        try:
            key = str(arguments.get("key") or "").strip()
            if not key:
                raise ValueError("key is required")
            if not control_context_active():
                return _browser_action_intent_required(
                    tool_name=tool,
                    action="browser.press",
                    arguments=arguments,
                    target=key,
                    rationale="Browser key presses require ActionIntent confirmation.",
                )
            page = await ensure_page()
            await page.keyboard.press(key)
            return _envelope(True, data={"url": page.url, "key": key}, tool_name=tool, level="browser_state", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="browser_state", idempotent=False)

    async def browser_get_images(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_get_images"
        try:
            page = await ensure_page()
            limit = bounded_int(arguments.get("limit"), default=30, minimum=1, maximum=100)
            images = await page.locator("img").evaluate_all(
                "(imgs, limit) => imgs.slice(0, limit).map((img) => ({src: img.currentSrc || img.src, alt: img.alt || '', width: img.naturalWidth || img.width, height: img.naturalHeight || img.height}))",
                limit,
            )
            return _envelope(True, data={"url": page.url, "images": images}, tool_name=tool, level="read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def browser_vision(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_vision"
        try:
            page = await ensure_page()
            shot = await page.screenshot(full_page=False)
            return _envelope(
                True,
                data={"url": page.url, "title": await page.title(), "screenshot_bytes": len(shot), "prompt": arguments.get("prompt")},
                tool_name=tool,
                level="read_only",
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def browser_console(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_console"
        limit = bounded_int(arguments.get("limit"), default=100, minimum=1, maximum=500)
        return _envelope(True, data={"messages": console[-limit:]}, tool_name=tool, level="read_only")

    async def browser_cdp(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_browser_cdp"
        try:
            method = str(arguments.get("method") or "").strip()
            if not method:
                raise ValueError("method is required")
            if not method.startswith(("Runtime.", "Page.", "DOM.", "Network.")):
                raise PermissionError("CDP method is outside the AIASK allowed namespaces")
            if not control_context_active():
                return _browser_action_intent_required(
                    tool_name=tool,
                    action="browser.cdp",
                    arguments=arguments,
                    target=method,
                    rationale="Browser CDP commands require ActionIntent confirmation.",
                )
            page = await ensure_page()
            session = await page.context.new_cdp_session(page)
            try:
                result = await session.send(method, dict(arguments.get("params") or {}))
            finally:
                await session.detach()
            return _envelope(True, data={"method": method, "result": result}, tool_name=tool, level="browser_state", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="browser_state", idempotent=False)

    async def computer_use(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_computer_use"
        action = str(arguments.get("action") or "status").strip().lower()
        enabled = _truthy_env("AIASK_AGENT_ENABLE_COMPUTER_USE")
        base_status = {
            "configured": enabled,
            "enabled": enabled,
            "backend": "browser_session",
            "os_desktop_control": False,
            "required_env": ["AIASK_AGENT_ENABLE_COMPUTER_USE"],
            "actions": ["status", "screenshot", "browser_click", "browser_type", "browser_key"],
        }
        if action == "status":
            return _envelope(True, data=base_status, tool_name=tool, level="read_only")
        if not enabled:
            return _envelope(
                False,
                data=base_status,
                error="computer_use is disabled",
                tool_name=tool,
                level="browser_state",
                idempotent=False,
            )
        try:
            if action in {"browser_click", "browser_type", "browser_key"} and not control_context_active():
                return _browser_action_intent_required(
                    tool_name=tool,
                    action="browser.computer_use",
                    arguments=arguments,
                    target=str(arguments.get("selector") or arguments.get("key") or action),
                    rationale="Computer-use browser interaction requires ActionIntent confirmation.",
                )
            page = await ensure_page()
            if action == "screenshot":
                shot = await page.screenshot(full_page=bool(arguments.get("full_page", False)))
                include_base64 = bool(arguments.get("include_base64", False))
                data: dict[str, Any] = {
                    **base_status,
                    "url": page.url,
                    "title": await page.title(),
                    "screenshot_bytes": len(shot),
                    "image_format": "png",
                }
                if include_base64:
                    data["screenshot_base64"] = base64.b64encode(shot).decode("ascii")
                return _envelope(True, data=data, tool_name=tool, level="read_only", target=page.url)
            if action == "browser_click":
                selector = str(arguments.get("selector") or "").strip()
                if not selector:
                    raise ValueError("selector is required")
                await page.locator(selector).first.click()
                return _envelope(True, data={**base_status, "url": page.url, "selector": selector}, tool_name=tool, level="browser_state", target=selector, idempotent=False)
            if action == "browser_type":
                selector = str(arguments.get("selector") or "").strip()
                text = str(arguments.get("text") or "")
                if not selector:
                    raise ValueError("selector is required")
                await page.locator(selector).first.fill(text)
                return _envelope(True, data={**base_status, "url": page.url, "selector": selector, "chars": len(text)}, tool_name=tool, level="browser_state", target=selector, idempotent=False)
            if action == "browser_key":
                key = str(arguments.get("key") or "").strip()
                if not key:
                    raise ValueError("key is required")
                await page.keyboard.press(key)
                return _envelope(True, data={**base_status, "url": page.url, "key": key}, tool_name=tool, level="browser_state", target=key, idempotent=False)
            raise ValueError(f"unsupported computer_use action: {action}")
        except Exception as exc:
            return _envelope(False, data=base_status, error=str(exc), tool_name=tool, level="browser_state", idempotent=False)

    return ManagedHandlers({
        "agent_computer_use": computer_use,
        "agent_browser_navigate": browser_navigate,
        "agent_browser_snapshot": browser_snapshot,
        "agent_browser_click": browser_click,
        "agent_browser_type": browser_type,
        "agent_browser_extract": browser_extract,
        "agent_browser_scroll": browser_scroll,
        "agent_browser_back": browser_back,
        "agent_browser_press": browser_press,
        "agent_browser_get_images": browser_get_images,
        "agent_browser_vision": browser_vision,
        "agent_browser_console": browser_console,
        "agent_browser_cdp": browser_cdp,
    }, aclose=close_browser)
