# Quant Core Backtest, Factor, DSL, And Runtime

## Backtest

Primary folder: `packages/aiask-quant-core/src/aiask_quant_core/backtest`.

Important areas:

- `packages/aiask-quant-core/src/aiask_quant_core/backtest/engine.py` provides the single-instrument and portfolio entry points. Use the public API for integration.
- Built-in, single-factor, multi-factor, fundamental, macro timing, DSL, and expanded factory strategies.
- Parallel backtest helpers and artifacts/analytics.

Changing execution semantics, costs, slippage, sample windows, benchmark behavior, or returned metrics requires tests because Strategy Factory and AKShare MCP may interpret historical outputs.

## Factors And Data Pipeline

Primary folders:

- `packages/aiask-quant-core/src/aiask_quant_core/factor_calculator/`: technical, volume, volatility, fundamental, analysis.
- `packages/aiask-quant-core/src/aiask_quant_core/data_pipeline/`: condition stats, cross-section utilities.
- `packages/aiask-quant-core/src/aiask_quant_core/risk_model.py` and `packages/aiask-quant-core/src/aiask_quant_core/slippage.py`.

Keep numerical behavior stable and explicit. Do not silently swap formulas or units.

## Strategy DSL

Primary files:

- `packages/aiask-quant-core/src/aiask_quant_core/strategy_dsl.py` owns normalization, validation and expression evaluation.
- `packages/aiask-quant-core/src/aiask_quant_core/backtest/dsl_strategy.py` adapts the DSL to the backtest API.

The DSL is used by generated strategy flows. Preserve validation errors, runtime assumptions, and compatibility with Strategy Factory generated specs.

## Integration Boundaries

- AKShare MCP may adapt Quant Core features into MCP tools.
- Strategy Factory may consume backtest, storage, DSL, and trade prediction contracts.
- Follow the declared package dependencies when integrating the Agent or external clients.
