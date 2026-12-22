"""Ownership boundary for the shared host database and cycle-owned read-only handles."""
from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


class IncubationStore:
    def __init__(self, db_provider: Callable[[], Any] | None = None):
        self._db_provider = db_provider

    async def _host_store(self) -> Any:
        provider = self._db_provider
        if provider is None:
            from akshare_mcp.storage import get_db

            provider = get_db
        database = provider()
        return await database if inspect.isawaitable(database) else database

    async def get_db(self) -> Any:
        database = await self._host_store()
        await database.initialize()
        return database

    async def get_read_only_db(self) -> Any:
        from aiask_quant_core.storage.sqlite import SQLiteAdapter

        # Resolve only the configured file. Initializing the writable instance
        # would allow migrations or maintenance writes before a dry cycle.
        host = await self._host_store()
        database = SQLiteAdapter(path=host.path, read_only=True)
        try:
            await database.initialize()
        except BaseException:
            try:
                await database.close()
            except Exception as exc:
                logger.warning("Failed to close uninitialized read-only incubation store: %s", exc)
            raise
        return database
