"""Legacy class-level research entry point for external callers."""
from __future__ import annotations

from ..application.research.factor_research_builder import FactorResearchBuilder as _Builder
from ..runtime.composition import compatibility_providers


class FactorResearchBuilder(_Builder):
    @classmethod
    async def build(cls, db, snapshot, *, read_only: bool = False):
        providers = compatibility_providers(db=db)
        scheduler = providers.factor_scheduler
        options = {"read_only": True} if read_only else {}
        return await _Builder(
            scheduler=scheduler() if callable(scheduler) else scheduler,
            pool_provider=providers.factor_pool_gateway,
            queries=providers.factor_research_queries,
            lifecycle=providers.strategy_lifecycle_shared_runtime,
        ).build(db, snapshot, **options)
