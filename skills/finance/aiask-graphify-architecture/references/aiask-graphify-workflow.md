# AIASK Graphify Workflow

## Evidence Sources

For a clean Git checkout the default graph lives in `.aiask-local/evidence/code-graph/<revision>/curated/`. Check the parent manifest and compare it with `git rev-parse HEAD`. Agent returns `CODE_GRAPH_UNAVAILABLE` when the default graph cannot be verified. Verify key claims against the repository.

- Current node, dependency and route evidence in `core.graph.json`, `CURATED_SUMMARY.json` and `endpoint-map.json`
- `CLAUDE.md` and `docs/architecture/runtime.md`, with current code taking precedence
- package manifests in the order recorded by `requirements/local.txt`:
  - `packages/agent/pyproject.toml`
  - `packages/akshare-mcp/pyproject.toml`
  - `packages/strategy-factory/pyproject.toml`
  - `packages/aiask-quant-core/pyproject.toml`
  - `packages/finance-mcp-servers/pyproject.toml`
  - `packages/data-mcp/pyproject.toml`
  - `packages/aiask-skills/pyproject.toml`
  - `packages/reference-host/pyproject.toml`
  
## Key Implementation Areas

- Agent HTTP runtime: `packages/agent/src/aiask_agent/server.py`
- Agent tool registry and safety: `packages/agent/src/aiask_agent/tool_registry.py`, `packages/agent/src/aiask_agent/tools/policy.py`
- AKShare MCP server and tools: `packages/akshare-mcp/src/akshare_mcp/server.py`, `packages/akshare-mcp/src/akshare_mcp/tools/`, `packages/akshare-mcp/src/akshare_mcp/services/`
- Strategy Factory public facade: `packages/strategy-factory/src/strategy_factory/api/facade.py`
- Quant Core: `packages/aiask-quant-core/src/aiask_quant_core/backtest`, `factor_calculator`, `storage/sqlite`
- Finance MCP guards: `packages/finance-mcp-servers/src/aiask_finance_mcp/_shared/trade_guard.py`

## Report Guidance

When the user asks what the project does, do not lead with risks. Lead with:

- what AIASK is
- how Agent, MCP, Strategy Factory, Quant Core, skills and runners connect
- what implemented workflows exist
- how the project can help the user

Then add readiness and risk constraints.

## Validation

For report-only work, validate:

- expected report file exists
- required headings exist
- referenced local paths exist
- no secret-value patterns are present
- Markdown diff check passes

Build locally with `make code-graph`. The parser reads tracked Python sources without importing the application. Preserve historical reports and externally supplied graphs separately. See `docs/development/code-graph.md` for refresh and verification commands.

For broader readiness validation, run `make check`, `make test-root` and `make test` with the configured project interpreter.
