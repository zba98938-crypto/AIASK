"""Bind AKShare MCP decorators to local callables, without a server or shared registry."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any


class _CaptureMCP:
    def __init__(self) -> None:
        self.tools: dict[str, Callable[..., Any]] = {}

    def _capture(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        self.tools[fn.__name__] = fn
        return fn

    def tool(self, *args: Any, **kwargs: Any) -> Callable[..., Any]:
        # Both @mcp.tool and @mcp.tool(...) use the Python function name here.
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return self._capture(args[0])
        return self._capture


def bind_tool(
    register: Callable[[_CaptureMCP], Any],
    name: str,
    *,
    missing: str | None = None,
) -> Callable[..., Any]:
    capture = _CaptureMCP()
    register(capture)
    fn = capture.tools.get(name)
    if not callable(fn):
        raise RuntimeError(missing or f"{name} was not registered")
    return fn


async def resolve_result(value: Any) -> Any:
    """Accept sync and async handlers without changing exceptions or cancellation."""
    if inspect.isawaitable(value):
        return await value
    return value
