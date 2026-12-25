# AIASK Test Commands

Run from the repository root. Use the designated interpreter or an isolated project environment with the test profile installed. Run each command in the same shell.

```bash
PY=/opt/miniconda3/envs/aiask/bin/python
make check PY="$PY"
```

## Agent

High-value targeted tests:

- `"$PY" -B -m pytest -q packages/agent/tests/test_tool_registry.py`
- `"$PY" -B -m pytest -q packages/agent/tests/test_workbench_contracts.py`
- `"$PY" -B -m pytest -q packages/agent/tests/test_financial_manager_api.py`
- `"$PY" -B -m pytest -q packages/agent/tests/test_capabilities_api.py`
- `"$PY" -B -m pytest -q packages/agent/tests/test_intents.py`
- `"$PY" -B -m pytest -q packages/agent/tests/test_gateway_daemon.py packages/agent/tests/test_gateway_daemon_phase2.py packages/agent/tests/test_gateway_daemon_phase4.py`
- `"$PY" -B -m pytest -q packages/agent/tests/test_endpoint_drift_gate.py`

## Strategy Factory

Targeted tests:

- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_cycle_pipeline.py`
- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_candidate_pipeline_observe_first.py`
- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_stock_strategy_router_p1_2.py`
- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_trade_prediction_contract_p0.py`
- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_runtime_toggles.py`
- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_readiness_service.py`
- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_strategy_trade_prediction_p0.py`
- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_storage_json_caps.py`
- `"$PY" -B -m pytest -q packages/strategy-factory/tests/test_list_signal_forward_returns.py`

Run the package suite after changing shared logic.

- `"$PY" -B -m pytest -q packages/strategy-factory/tests`

## AKShare MCP

Pick tests by domain:

- Data source/TDX/TQCenter: `packages/akshare-mcp/tests/test_data_source_tdx_routing.py`, `packages/akshare-mcp/tests/test_tdx_phase3_tools_e2e.py`, `packages/akshare-mcp/tests/test_tdx_storage_phase8.py`
- Data readiness/freshness: `packages/akshare-mcp/tests/test_p0_1_data_readiness.py`, `packages/akshare-mcp/tests/test_warmup_audit_scripts_contract.py`
- Factor mining/research: `packages/akshare-mcp/tests/test_factor_catalog_p1_3.py`, `packages/akshare-mcp/tests/test_qc_pipeline_p2_1.py`, `packages/akshare-mcp/tests/test_batch_ic_neutralize_p0_2.py`
- Incubation/hit-rate: `packages/akshare-mcp/tests/test_hit_rate_matrix_p3_1.py`, `packages/akshare-mcp/tests/test_hit_rate_reporter_matrix_p3_1.py`
- Theme/event graph: `packages/akshare-mcp/tests/test_theme_graph_schema.py`
- Manager/contracts: `packages/akshare-mcp/tests/test_strategy_mgr_capabilities_health.py`, `packages/akshare-mcp/tests/test_tool_argument_contract.py`

## Quant Core

Targeted tests:

- `"$PY" -B -m pytest -q packages/aiask-quant-core/tests/test_kline_index_validator_fix10.py`

## Finance MCP Servers

Use package tests and negative guardrail checks. Do not run commands that place or cancel real orders unless the user explicitly requests live trading validation and provides the required guarded environment.

## Integration

Run `make test-root PY="$PY"` for collection, both import orders and the complete suite. Use `make test PY="$PY"` to check the eight packages separately.
