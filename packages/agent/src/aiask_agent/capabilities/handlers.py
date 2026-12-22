"""Tool mappings whose shared resources belong to the consuming registry."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any


class ManagedHandlers(dict[str, Any]):
    def __init__(self, tools: dict[str, Any], *, aclose: Callable[[], Awaitable[None]]) -> None:
        super().__init__(tools)
        self.aclose = aclose
