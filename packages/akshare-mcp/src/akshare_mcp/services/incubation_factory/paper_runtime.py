"""Lifecycle of paper engines owned by a host incubation daemon."""
from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def enabled(name: str) -> bool:
    return os.getenv(name, "true").strip().lower() in {"1", "true", "yes", "on"}


def matching_engine():
    from ..matching_engine import get_matching_engine

    return get_matching_engine()


def nav_engine():
    from ..nav_engine import get_nav_engine

    return get_nav_engine()


class PaperRuntime:
    def __init__(self, *, dry_run: bool, owns_paper_trading: bool | None):
        if owns_paper_trading is None:
            owns_paper_trading = enabled("INCUBATION_FACTORY_OWNS_PAPER_TRADING")
        self.owned = bool(owns_paper_trading) and not dry_run
        self._started = False
        self._engines: list[Any] = []

    async def start(self) -> None:
        if not self.owned or self._started:
            return
        self._started = True
        for toggle, factory in (
            ("MATCHING_ENGINE_ENABLED", matching_engine),
            ("NAV_ENGINE_ENABLED", nav_engine),
        ):
            if not enabled(toggle):
                continue
            try:
                engine = factory()
                engine.start()
            except Exception as exc:
                logger.warning("Incubation paper engine %s failed to start: %s", toggle, exc)
            else:
                self._engines.append(engine)

    async def stop(self) -> None:
        engines, self._engines = self._engines, []
        self._started = False
        for engine in engines:
            try:
                shutdown = getattr(engine, "shutdown", None)
                if callable(shutdown):
                    await shutdown(grace_sec=2.0)
                else:
                    engine.stop()
            except Exception as exc:
                logger.warning("Incubation paper engine %s shutdown failed: %s", type(engine).__name__, exc)
