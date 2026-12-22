"""Adapt research outcomes to the existing MCP metadata contract."""
from ...services.factors.research import ResearchResult


def research_response(result: ResearchResult, ok, fail) -> dict:
    if result.error is None:
        return ok(result.data, source_chain=result.source_chain)
    response = fail(result.error, source_chain=result.source_chain)
    if result.data is not None:
        response["data"] = result.data
    return response
