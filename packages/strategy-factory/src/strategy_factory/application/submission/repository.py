"""Optional persistence capabilities shared by submission services."""

from __future__ import annotations

import inspect
from typing import Any


def optional_method(db: Any, name: str):
    method = getattr(db, name, None)
    if not callable(method):
        return None
    if type(method).__module__.startswith("unittest.mock") and not hasattr(method, "await_count"):
        return None
    return method


async def optional_call(db: Any, name: str, *args, **kwargs):
    method = optional_method(db, name)
    if method is None:
        return None
    result = method(*args, **kwargs)
    return await result if inspect.isawaitable(result) else result
