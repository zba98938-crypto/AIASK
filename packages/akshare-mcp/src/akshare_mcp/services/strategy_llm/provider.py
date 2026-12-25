"""Strategy provider assembly and shared-client ownership."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import httpx

from .config import StrategyLLMConfig
from .normalization import CandidateNormalization
from .prompts import StrategyPrompts
from .runtime import StrategyRuntime

logger = logging.getLogger(__name__)


class StrategyLLMProvider(StrategyRuntime, StrategyPrompts, CandidateNormalization):
    def __init__(self, config: Optional[StrategyLLMConfig] = None):
        self.config = config or StrategyLLMConfig.from_env()
        self._recent_timeout_streak = 0
        self._recent_timeout_cooldown_until = 0.0
        self._recent_connectivity_streak = 0
        self._recent_connectivity_cooldown_until = 0.0
        self._recent_overload_streak = 0
        self._recent_overload_cooldown_until = 0.0
        self._last_failure_type: Optional[str] = None
        self._last_failure_status_code: Optional[int] = None
        self._compatibility_cooldown_until = 0.0
        self._last_compatibility_failure_metrics: dict[str, Any] = {}
        self._client: httpx.AsyncClient | Any | None = None
        self._request_semaphore = asyncio.Semaphore(max(1, int(self.config.max_concurrency or 1)))
        self._runtime_loop_id: Optional[int] = None

    async def close(self) -> None:
        """关闭共享 HTTP 连接池。"""
        client = self._client
        self._client = None
        try:
            if client is not None:
                await client.aclose()
        except Exception as _swallowed:
            logger.warning("closing strategy LLM client: %s and continued: %s", type(_swallowed).__name__, _swallowed)
            pass
        self._runtime_loop_id = None

    def is_enabled(self) -> bool:
        return bool(self.config.enabled and self.config.base_url and self.config.api_key and self.config.model)


_strategy_llm_provider: Optional[StrategyLLMProvider] = None


def get_strategy_llm_provider() -> StrategyLLMProvider:
    global _strategy_llm_provider
    if _strategy_llm_provider is None:
        _strategy_llm_provider = StrategyLLMProvider()
    return _strategy_llm_provider


async def close_strategy_llm_provider() -> None:
    global _strategy_llm_provider
    provider = _strategy_llm_provider
    _strategy_llm_provider = None
    if provider is None:
        return
    await provider.close()
