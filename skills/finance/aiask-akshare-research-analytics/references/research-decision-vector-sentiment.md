# Research, LLM, Vector, And Sentiment

## Strategy And LLM Runtime

Current services include staged strategy generation, strategy specs, runtime contracts, LLM provider normalization/runtime, markdown/prose JSON extraction, event-stream replay handling, provider cooldown/availability logic, and staged-output validators.

Important files:

- `packages/akshare-mcp/src/akshare_mcp/services/strategy_llm/runtime.py`
- `packages/akshare-mcp/src/akshare_mcp/services/strategy_llm/normalization.py`
- `services/_strategy_generators_*`
- `packages/akshare-mcp/src/akshare_mcp/services/strategy_spec/`
- `packages/akshare-mcp/src/akshare_mcp/services/strategy_stages.py`

Useful tests:

- `packages/akshare-mcp/tests/test_strategy_llm_provider_runtime.py`
- `packages/akshare-mcp/tests/test_strategy_stages_validators.py`
- `packages/akshare-mcp/tests/test_strategy_pipeline_quality_fixes.py`
- `packages/akshare-mcp/tests/test_strategy_review_workflow_contract.py`

## Factor And Regime Research

Current areas include factor catalog, external research, profile/regime analysis, per-symbol regime, batch IC neutralization, forward horizons, factor validation bootstrap, and QC pipeline integration.

Useful tests:

- `packages/akshare-mcp/tests/test_factor_catalog_p1_3.py`
- `packages/akshare-mcp/tests/test_factor_external_research.py`
- `packages/akshare-mcp/tests/test_profile_regime_p1_1.py`
- `packages/akshare-mcp/tests/test_per_symbol_regime_p0_3.py`
- `packages/akshare-mcp/tests/test_batch_ic_neutralize_p0_2.py`
- `packages/akshare-mcp/tests/test_forward_horizons_p2_2.py`
- `packages/akshare-mcp/tests/test_qc_pipeline_p2_1.py`

## Vector/Search/Governance

Vector services include platform backends, indexes, profiles, search, governance, unified vector benchmark, optimize bootstrap, and backfill. Keep vector contracts explicit and avoid runtime-inference-only behavior.

Useful tests:

- `packages/akshare-mcp/tests/test_tool_catalog_vector_contracts.py`
- `packages/akshare-mcp/tests/test_reduce_semantics.py`
- `packages/akshare-mcp/tests/test_provider_contracts.py`
