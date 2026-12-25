"""Exceptions shared by the strategy provider and its callers."""
from __future__ import annotations

from typing import Any, Optional


class StrategyLLMRequestError(RuntimeError):
    def __init__(self, message: str, *, metrics: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.metrics = dict(metrics or {})


class StrategyLLMProviderCompatibilityError(ValueError):
    def __init__(self, message: str, *, metrics: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.metrics = dict(metrics or {})


class StrategyLLMResponseParseError(ValueError):
    """Non-empty provider response content could not be parsed as model JSON."""
