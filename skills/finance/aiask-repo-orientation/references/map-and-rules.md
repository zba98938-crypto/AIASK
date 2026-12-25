# AIASK Map And Rules

## Source Of Truth

The repository is moving faster than historical docs and user-level skills. For every AIASK task, inspect current implementation files, package manifests, tests, and graph artifacts before making claims or edits.

Query the graph built from the exact clean revision. The command `make code-graph` publishes to `.aiask-local/evidence/code-graph/<revision>/`. Check the revision, source state and timestamps against `docs/development/code-graph.md`. Keep historical graphs separate.

## Package Map

### `packages/agent`

FastAPI Agent runtime and system control plane. It owns:

- HTTP APIs for clients, model responses, runs, sessions, intents, approvals, MCP aggregation, skills, plugins, gateway, connectors, jobs, webhooks, RL, learning, and diagnostics.
- Model-visible `agent_*` tool registry and toolset policy.
- ActionIntent approval flow and control-token gated operations.
- Native/full adapters for file, terminal, browser, web, media, todo, memory, jobs, gateway, Home Assistant, Feishu, Discord, RL, MoA, security, plugins, and skills.

### `packages/akshare-mcp`

Financial MCP server, data acquisition, tool surface, resources/prompts, manager plane, strategy/quant/research services, TDX/TQCenter routing, data readiness, vector/search, stock analysis, factor research, incubation, paper/live/execution manager support, and theme/event graph operations.

### `packages/strategy-factory`

Strategy Factory domain package. Current important areas include scheduler/cycle pipeline, observe-first and stock-first modes, admission authority, stock strategy router, trade prediction contract, budget feedback, readiness service, paper trading bridge, theme exposure/regression, quality gates, backtest filter, dedupe, submitter, elimination, and public facade contracts.

### `packages/aiask-quant-core`

Shared quant primitives without MCP or Strategy Factory ownership. It owns backtest engines, factor calculators, DSL/runtime support, SQLite schemas and storage, strategy trade prediction, strategy/factory JSON budget helpers, vector storage, TDX storage, kline validation, signal tracking, slippage, and risk primitives.

### `packages/finance-mcp-servers`

External finance software MCP servers for Tongdaxin, Tonghuashun, Eastmoney, and QMT. Read-only market/account operations and live order/cancel operations must stay separated by broker-token guardrails.

### Other installable packages

- `packages/data-mcp` provides the neutral data MCP entry point.
- `packages/aiask-skills` distributes the canonical finance bundle.
- `packages/reference-host` exercises host contracts without the Agent.

### Operational scripts

Use `-m strategy_factory.cli.supervisor` with the selected Python. Shell and PowerShell launchers are under `scripts/ops/factories/`; see `docs/ops/entrypoint-migration.md` for retired commands.

## Non-Negotiable Boundaries

- Clients call the Agent HTTP API or use the documented MCP interfaces.
- Agent -> model-visible tools through `agent_*` facade only.
- AKShare managers are internal/provider-facing; clients and model tools must not expose raw manager names.
- Strategy, factor, incubation, execution, gateway delivery, plugin mutation, file/terminal/browser writes, and live trading are side-effectful and must keep visible guardrails.
- Live trading/order paths require explicit token/confirmation and rejected envelopes that surface trade-risk metadata.

## Skill distribution

Edit the canonical files in `skills/finance/`. Verify the direct wheel, source distribution and rebuilt wheel using the project build environment in `docs/ops/dependencies.md`. From the repository root, run `"$PY" -B scripts/testing/check_skill_artifacts.py`. Only the packaging hook creates the installed bundle.
