"""Factory research asks the host for two bounded reads."""
from types import SimpleNamespace

import pytest

from strategy_factory.application.research._research_context_sources import (
    load_governed_candidate_pool, load_model_registry_lineage,
)


@pytest.mark.asyncio
async def test_queries_have_no_transport_and_preserve_identity():
    calls = []

    class Queries:
        async def active_pool(self, *, codes, limit):
            calls.append((codes, limit))
            return {"active_pool": {"count": 1}, "summary": {"quality": None}}
        async def model_lineage(self, *, validation_ids, generation_ids, limit):
            calls.append((validation_ids, generation_ids, limit))
            return {"items": [{"validation_artifact_id": "v", "score": 0}]}

    queries = Queries()
    builder = SimpleNamespace(_normalize_codes=lambda values: sorted(set(values)))
    pool = await load_governed_candidate_pool(builder, {"candidate_codes": ["A", "A"]}, queries=queries)
    assert pool == {"active_pool": {"count": 1}, "summary": {"quality": None}, "available": True}
    lineage = await load_model_registry_lineage(
        builder, [{"artifact_id": "v", "source_generation_artifact_id": "g"}] * 2, queries=queries,
    )
    assert calls == [(["A"], 80), (["v"], ["g"], 10)]
    assert lineage["by_validation_artifact_id"]["v"]["score"] == 0
    missing = await load_governed_candidate_pool(builder, {}, queries=None)
    assert missing["available"] is False and missing["reason"]
