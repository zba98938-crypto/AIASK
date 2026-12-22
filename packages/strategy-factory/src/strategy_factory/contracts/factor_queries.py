"""Host-owned factor catalog reads used by factory research."""
from typing import Protocol


class FactorResearchQueries(Protocol):
    async def active_pool(self, *, codes: list[str], limit: int) -> dict: ...

    async def model_lineage(self, *, validation_ids: list[str], generation_ids: list[str], limit: int) -> dict: ...
