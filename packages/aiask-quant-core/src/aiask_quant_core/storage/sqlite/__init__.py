"""SQLite storage adapter package.

The public surface intentionally keeps the historical async methods used by the
MCP tools while the runtime backend is now a local SQLite database.
"""

from __future__ import annotations

import asyncio
import atexit
import inspect
import logging
import threading
import weakref
from pathlib import Path
from typing import Any, Awaitable, Optional, TypeVar

from ..runtime_hooks import (
    StorageContext,
    default_storage_context,
    iter_cleanup_callbacks,
)
from .paper_ledger import PaperLedgerRepository
from .repositories import (
    MARKET_METHODS,
    PAPER_LEDGER_METHODS,
    VECTOR_METHODS,
    MarketReadRepository,
    MarketStorage,
    VectorRepository,
)
from .repository import RepositoryProvider, SQLiteRepository, repository_provider
from .schema import SchemaBase

logger = logging.getLogger(__name__)
T = TypeVar("T")


class SQLiteAdapter(SchemaBase):
    """One driver shared by narrow repositories and the legacy aggregate API."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        read_only: bool = False,
        storage_context: StorageContext | None = None,
    ):
        super().__init__(path, read_only=read_only)
        self.storage_context = storage_context if storage_context is not None else default_storage_context()
        self.vector = VectorRepository(self)
        self._market_storage = MarketStorage(self)
        self.market = MarketReadRepository(self._market_storage)
        self.paper_ledger = PaperLedgerRepository(self)
        self._expose(self._market_storage, MARKET_METHODS)
        self._expose(self.vector, VECTOR_METHODS)
        self._expose(self.paper_ledger, PAPER_LEDGER_METHODS)
        self._factory_repository: SQLiteRepository | None = None
        provider = repository_provider()
        if provider is not None:
            self._bind_factory(provider)

    def _expose(self, repository: SQLiteRepository, names: frozenset[str]) -> None:
        # Runtime-checkable Protocols use static lookup on Python 3.12+.
        # Bind only declared compatibility methods, leaving helpers private.
        for name in names:
            setattr(self, name, getattr(repository, name))

    def _bind_factory(self, provider: RepositoryProvider) -> SQLiteRepository:
        repository = provider.build(self)
        self._expose(repository, provider.exports)
        self._factory_repository = repository
        return repository

    @property
    def factory(self) -> SQLiteRepository:
        if self._factory_repository is not None:
            return self._factory_repository
        provider = repository_provider()
        if provider is None:
            raise AttributeError("no factory repository provider registered")
        return self._bind_factory(provider)

    def __getattr__(self, name: str) -> Any:
        # Bootstrap can finish after a host obtained its adapter, before use.
        provider = repository_provider()
        if provider is not None and name in provider.exports:
            return getattr(self.factory, name)
        raise AttributeError(name)


_db_instance: Optional[SQLiteAdapter] = None
_db_instances_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, SQLiteAdapter] = weakref.WeakKeyDictionary()
_db_instances_by_thread: dict[int, SQLiteAdapter] = {}
_db_instance_lock = threading.Lock()
_shutdown_registered = False
_cleanup_callbacks_running = False


def _snapshot_instances_locked() -> list[SQLiteAdapter]:
    instances: list[SQLiteAdapter] = []
    seen: set[int] = set()
    for instance in list(_db_instances_by_loop.values()) + list(_db_instances_by_thread.values()) + [_db_instance]:
        if instance is None:
            continue
        marker = id(instance)
        if marker in seen:
            continue
        seen.add(marker)
        instances.append(instance)
    return instances


def _refresh_legacy_alias_locked() -> None:
    global _db_instance
    remaining = _snapshot_instances_locked()
    _db_instance = remaining[0] if remaining else None


async def _flush_cleanup_callbacks() -> None:
    global _cleanup_callbacks_running
    if _cleanup_callbacks_running:
        return
    _cleanup_callbacks_running = True
    await asyncio.sleep(0)
    await asyncio.sleep(0.01)
    try:
        for callback in iter_cleanup_callbacks():
            try:
                result = callback()
                if inspect.isawaitable(result):
                    await asyncio.shield(result)
            except Exception as exc:
                logger.warning("[storage] cleanup callback failed: %s", exc)
    finally:
        _cleanup_callbacks_running = False


async def drain_cleanup_callbacks() -> None:
    await _flush_cleanup_callbacks()


async def _close_instance(instance: Optional[SQLiteAdapter]) -> None:
    if instance is not None:
        await asyncio.shield(instance.close())


async def _close_all_db_instances() -> None:
    global _db_instance, _db_instances_by_loop, _db_instances_by_thread
    with _db_instance_lock:
        instances = _snapshot_instances_locked()
        _db_instance = None
        _db_instances_by_loop = weakref.WeakKeyDictionary()
        _db_instances_by_thread = {}
    first_error: Exception | None = None
    for instance in instances:
        try:
            await _close_instance(instance)
        except Exception as exc:
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error


def _safe_shutdown_db_atexit() -> None:
    with _db_instance_lock:
        instances = _snapshot_instances_locked()
    if not instances:
        return
    try:
        asyncio.run(_close_all_db_instances())
    except Exception as exc:
        logger.warning("[storage] SQLite shutdown failed: %s", exc)


def _ensure_shutdown_hook_registered() -> None:
    global _shutdown_registered
    if _shutdown_registered:
        return
    atexit.register(_safe_shutdown_db_atexit)
    _shutdown_registered = True


def get_db() -> SQLiteAdapter:
    """Return the SQLite adapter for the current event loop/thread."""

    global _db_instance
    _ensure_shutdown_hook_registered()
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    with _db_instance_lock:
        thread_id = threading.get_ident()
        if current_loop is not None:
            instance = _db_instances_by_loop.get(current_loop)
            if instance is None:
                instance = SQLiteAdapter()
                _db_instances_by_loop[current_loop] = instance
        else:
            instance = _db_instances_by_thread.get(thread_id)
            if instance is None:
                instance = SQLiteAdapter()
                _db_instances_by_thread[thread_id] = instance
        _db_instance = instance
        return instance


async def close_db() -> None:
    """Close the SQLite adapter for the current event loop/thread."""

    global _db_instance

    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    with _db_instance_lock:
        thread_id = threading.get_ident()
        # A failed close must leave the original shared handle discoverable.
        loop_db = _db_instances_by_loop.get(current_loop) if current_loop is not None else None
        thread_db = _db_instances_by_thread.get(thread_id)
        for db in (loop_db, thread_db):
            if db is not None:
                db._check_can_close()
        instances: list[SQLiteAdapter] = []
        if current_loop is not None:
            instance = _db_instances_by_loop.pop(current_loop, None)
            if instance is not None:
                instances.append(instance)
            # ``get_db()`` may be called before an event loop exists. That
            # adapter is kept in the thread registry and can later be used by
            # code running on the same thread. Close it during loop cleanup as
            # well, otherwise it leaks across tests/requests and keeps an old
            # SQLite path alive after an environment override.
            thread_instance = _db_instances_by_thread.pop(thread_id, None)
            if thread_instance is not None and thread_instance not in instances:
                instances.append(thread_instance)
        else:
            instance = _db_instances_by_thread.pop(thread_id, None)
            if instance is not None:
                instances.append(instance)
        closed_ids = {id(item) for item in instances}
        if _db_instance is not None and id(_db_instance) in closed_ids:
            _db_instance = None
        _refresh_legacy_alias_locked()

    for instance in instances:
        await _close_instance(instance)


async def await_with_db_cleanup(awaitable: Awaitable[T]) -> T:
    try:
        return await awaitable
    finally:
        try:
            await asyncio.shield(close_db())
        except Exception as exc:
            logger.warning("[storage] SQLite shutdown failed during cleanup: %s", exc)
        try:
            await asyncio.shield(_flush_cleanup_callbacks())
        except Exception as exc:
            logger.warning("[storage] cleanup callback drain failed: %s", exc)


def run_with_db_cleanup(awaitable: Awaitable[T]) -> T:
    return asyncio.run(await_with_db_cleanup(awaitable))


__all__ = [
    "SQLiteAdapter",
    "MarketReadRepository",
    "PaperLedgerRepository",
    "VectorRepository",
    "StorageContext",
    "get_db",
    "close_db",
    "drain_cleanup_callbacks",
    "await_with_db_cleanup",
    "run_with_db_cleanup",
]
