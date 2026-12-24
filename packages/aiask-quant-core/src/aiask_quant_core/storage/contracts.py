"""Market provider contract. Domain lifecycle contracts belong to their consumers."""

from __future__ import annotations

from typing import Any, Mapping, Protocol, runtime_checkable


MARKET_DATA_REPOSITORY_METHODS: tuple[str, ...] = (
    "get_klines",
    "get_limit_up_stats",
    "get_factor_ic_history",
    "list_stock_universe",
)


@runtime_checkable
class MarketDataRepository(Protocol):
    """Raw market-data reads. Stays with the data provider.

    ``strategy-factory`` depends on this as a *consumer*. Keeping it separate is
    what lets the factory tables move without dragging market tables along.
    """

    async def get_klines(self, code: str, limit: int = 500) -> list[Mapping[str, Any]]: ...

    async def get_limit_up_stats(self) -> Mapping[str, Any]: ...

    async def get_factor_ic_history(
        self, factor_name: str, horizon: str, limit: int
    ) -> list[Mapping[str, Any]]: ...

    async def list_stock_universe(
        self, limit: int = 200, offset: int = 0
    ) -> list[Mapping[str, Any]]: ...


__all__ = ["MARKET_DATA_REPOSITORY_METHODS", "MarketDataRepository"]
