"""The bundled factor schema must be readable without constructing a model client."""

from akshare_mcp.services.factor_llm_provider import (
    factor_candidate_runtime_schema,
    load_factor_candidate_schema,
)


def test_bundled_schema_resolves_factor_candidate_contract():
    published = load_factor_candidate_schema()
    runtime = factor_candidate_runtime_schema()
    assert published["title"] == runtime["title"] == "FactorGenerationEnvelope"
    assert published["required"] == ["candidates"]
    schema = published["properties"]["candidates"]
    assert schema["items"]["$ref"] == "#/$defs/FactorCandidate"
    assert schema["minItems"] == runtime["properties"]["candidates"]["minItems"]
    assert schema["maxItems"] == runtime["properties"]["candidates"]["maxItems"]
    candidate = published["$defs"]["FactorCandidate"]
    runtime_name = runtime["properties"]["candidates"]["items"]["$ref"].split("/")[-1]
    expected = runtime["$defs"][runtime_name]
    # The wire contract asks the provider for all six fields. The runtime
    # can fill in optional defaults when parsing an older response.
    assert set(candidate["required"]) == {
        "name", "hypothesis", "family", "inputs", "expression_dsl", "expected_holding_period",
    }
    assert set(expected["required"]) <= set(candidate["required"])
    assert set(candidate["properties"]) == set(expected["properties"])
