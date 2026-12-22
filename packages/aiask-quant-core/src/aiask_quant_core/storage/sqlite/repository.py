"""Bind repositories to a shared SQLite driver without importing domain owners."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol

from ..runtime_hooks import StorageContext


class RepositoryDriver(Protocol):
    storage_context: StorageContext

    def acquire(self) -> Any: ...


class SQLiteRepository:
    """Borrow a driver, preserving its current connection and transaction."""

    def __init__(self, driver: RepositoryDriver):
        self.acquire = driver.acquire
        self.storage_context = driver.storage_context


@dataclass(frozen=True)
class RepositoryProvider:
    build: Callable[[Any], SQLiteRepository]
    exports: frozenset[str]


_provider: RepositoryProvider | None = None


def register_repository_provider(build: Callable[[Any], SQLiteRepository], exports: frozenset[str]) -> None:
    """Install the optional domain provider during host bootstrap."""
    global _provider
    _provider = RepositoryProvider(build, exports)


def repository_provider() -> RepositoryProvider | None:
    return _provider


def clear_repository_provider() -> None:
    """Detach the host for future adapters. In-use repositories keep their driver."""
    global _provider
    _provider = None
