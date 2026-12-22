"""Bind repositories to a shared SQLite driver without importing domain owners."""

from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from typing import Any, Awaitable, Callable, ParamSpec, Protocol, TypeVar

from ..runtime_hooks import StorageContext


P = ParamSpec("P")
T = TypeVar("T")


def storage_keywords(**aliases: str):
    """Accept contract keywords without changing existing SQLite call signatures."""
    def decorate(method: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        @wraps(method)
        async def invoke(*args: P.args, **kwargs: P.kwargs) -> T:
            for public_name, sqlite_name in aliases.items():
                if public_name in kwargs:
                    if sqlite_name in kwargs:
                        raise TypeError(f"{method.__name__} received both {public_name} and {sqlite_name}")
                    kwargs[sqlite_name] = kwargs.pop(public_name)
            return await method(*args, **kwargs)

        return invoke

    return decorate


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
