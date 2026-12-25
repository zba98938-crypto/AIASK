# Quant Core Storage And Contracts

## Package Role

`packages/aiask-quant-core` owns shared quant primitives and storage contracts. It should not own Agent HTTP, AKShare MCP tool registration, Strategy Factory orchestration, or broker integration.

## SQLite Areas

Primary folder: `packages/aiask-quant-core/src/aiask_quant_core/storage/sqlite`.

Important areas:

- Market schemas split across `_schema_market_phase_*`.
- Strategy Factory owns schema definitions under `packages/strategy-factory/src/strategy_factory/infrastructure/schema/`. Quant Core calls the registered initializer from `packages/aiask-quant-core/src/aiask_quant_core/storage/sqlite/schema_strategy.py`.
- Strategy AI, strategy runtime, incubation, vector and signal repositories live in `packages/strategy-factory/src/strategy_factory/infrastructure/storage/`.
- TDX storage in `packages/aiask-quant-core/src/aiask_quant_core/storage/sqlite/tdx_storage.py`.
- Vector unified storage/index/doc helpers.
- Strategy factory JSON budget helpers in `packages/aiask-quant-core/src/aiask_quant_core/storage/sqlite/strategy_factory_json_budget.py`.
- Strategy Factory persists trade predictions in `packages/strategy-factory/src/strategy_factory/infrastructure/storage/strategy_trade_prediction.py`.

## Current Contract-Sensitive Tests

- `packages/strategy-factory/tests/test_strategy_trade_prediction_p0.py`: schema initialization, JSON round-trip, hash mutation rejection.
- `packages/strategy-factory/tests/test_storage_json_caps.py`: caps large strategy/factory JSON fields and backup behavior.
- `packages/aiask-quant-core/tests/test_kline_index_validator_fix10.py`: index/stock code validation.
- `packages/strategy-factory/tests/test_list_signal_forward_returns.py`: signal forward return listing.

## Rules

- Schema changes need focused tests and compatibility review for AKShare MCP and Strategy Factory.
- JSON caps should preserve latest useful summaries while preventing table bloat.
- Store provenance and integrity metadata where existing storage contracts expect it.
- Do not rewrite stored strategy/prediction semantics without explicit migration and tests.
