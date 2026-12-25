from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from .gateway import DeliveryRouter, GatewayConfigStore, GatewayMessageStore
from .runtime import AgentRuntime
from .runtime.factories import FullRuntimeManager


class AgentAppLifecycle:
    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        full_runtime_manager: FullRuntimeManager,
    ) -> None:
        self._runtime = runtime
        self._full_runtime_manager = full_runtime_manager
        self._daemon: Any = None

    def daemon(self) -> Any:
        return self._daemon

    @asynccontextmanager
    async def lifespan(self, _: Any) -> AsyncIterator[None]:
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(self._runtime.aclose)
            cleanup.push_async_callback(self._full_runtime_manager.aclose)
            from akshare_mcp.runtime import configure_local_strategy_factory_runtime

            configure_local_strategy_factory_runtime()
            if os.getenv("AIASK_GATEWAY_DAEMON_ENABLED", "").strip().lower() in {"1", "true", "yes"}:
                from .gateway_daemon import GatewayDaemon

                try:
                    daemon = GatewayDaemon(
                        runtime=self._runtime,
                        config=GatewayConfigStore(),
                        router=DeliveryRouter(),
                        messages=GatewayMessageStore(),
                    )
                    cleanup.push_async_callback(daemon.stop)
                    await daemon.start()
                    self._daemon = daemon
                except Exception as exc:
                    logging.getLogger(__name__).warning("Gateway daemon start failed: %s", exc)
            try:
                yield
            finally:
                self._daemon = None
