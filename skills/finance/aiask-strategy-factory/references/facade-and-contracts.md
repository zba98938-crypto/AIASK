# Strategy Factory Facade And Contracts

## Public Facade

Primary files:

- `packages/strategy-factory/src/strategy_factory/__init__.py`
- `packages/strategy-factory/src/strategy_factory/api/facade.py`
- `packages/strategy-factory/src/strategy_factory/api/dto.py`

Use the facade or established application service boundaries for public behavior. Avoid importing deep internals from AKShare MCP or Agent.

## Current Contract Areas

Application services and contracts include the following modules.

- `packages/strategy-factory/src/strategy_factory/application/cycle_pipeline.py` and `packages/strategy-factory/src/strategy_factory/application/cycle_runner.py`.
- `packages/strategy-factory/src/strategy_factory/application/factory_execution.py`, `packages/strategy-factory/src/strategy_factory/application/factory_scheduler.py`, and scheduler loop/runtime/analysis parts.
- `packages/strategy-factory/src/strategy_factory/application/services/admission_authority.py`, `packages/strategy-factory/src/strategy_factory/application/services/candidate_pipeline.py`, `packages/strategy-factory/src/strategy_factory/application/services/readiness_service.py`, `packages/strategy-factory/src/strategy_factory/application/submission/coordinator.py`, `packages/strategy-factory/src/strategy_factory/application/services/lifecycle_coordinator.py`.
- `packages/strategy-factory/src/strategy_factory/application/stock_strategy_router.py`, `packages/strategy-factory/src/strategy_factory/application/stock_strategy_matrix.py`, and matrix/router policy parts.
- `packages/strategy-factory/src/strategy_factory/contracts/trade_prediction_contract.py`.
- `packages/strategy-factory/src/strategy_factory/application/research/`: paper trading bridge, theme graph, theme exposure builder, theme response regression, walk-forward, statistical robustness, factor effectiveness, target baskets.
- `packages/strategy-factory/src/strategy_factory/application/budget/`, `packages/strategy-factory/src/strategy_factory/application/_combined_scan_report.py`, `packages/strategy-factory/src/strategy_factory/application/_cycle_success_summary.py`.
- `packages/strategy-factory/src/strategy_factory/application/submission_gate/` and `packages/strategy-factory/src/strategy_factory/application/submission/`.

## Agent And Manager Boundary

AKShare MCP owns `strategy_manager` integration and manager protocol. Agent owns model-visible `agent_*` facades and ActionIntent routes.

Agent-facing safe tools include read/status operations such as factory status/runs, review snapshot, domain events, incubation status, and factory event read facades. Mutations should use ActionIntent.

## Tests

Contract-sensitive tests include:

- `packages/strategy-factory/tests/test_public_contracts.py`
- `packages/strategy-factory/tests/test_package_decoupling_boundary.py`
- `packages/strategy-factory/tests/test_runtime_provider_boundary.py`
- `packages/strategy-factory/tests/test_trade_prediction_contract_p0.py`
- `packages/strategy-factory/tests/test_no_live_trading_boundary.py`
- `packages/strategy-factory/tests/test_strategy_factory_quality_fixes.py`
