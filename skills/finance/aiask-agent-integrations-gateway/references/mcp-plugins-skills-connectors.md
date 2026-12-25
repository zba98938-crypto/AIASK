# MCP, Plugins, Skills, And Connectors

## MCP Aggregation

Agent MCP APIs expose:

- `/v1/mcp/servers`
- `/v1/mcp/tools`
- `/v1/mcp/resources`
- `/v1/mcp/prompts`
- `/v1/mcp/oauth_status`
- `/v1/mcp/register-local`
- `/v1/mcp/discover`
- `/v1/mcp/oauth/start`
- `/v1/mcp/oauth/callback`
- `/v1/mcp/resources/read`
- `/v1/mcp/prompts/get`

Keep discovery, resource read, prompt get, and OAuth flows gated as currently designed. Dynamic MCP tools must not bypass `agent_*` policy or side-effect classification.

## Plugins And Runtime Skills

Agent plugin and skill APIs include:

- `/v1/skills`, `/v1/skills/{name}`
- `/v1/plugins`, `/v1/plugins/{name}`
- `/v1/plugins/{name}/tools/{tool}/test`
- `/v1/plugins/{name}/commands`
- `/v1/plugins/{name}/commands/{command}/test`

Important files:

- `packages/agent/src/aiask_agent/plugin_runtime.py`
- `packages/agent/src/aiask_agent/skill_packs.py`
- `packages/agent/src/aiask_agent/capabilities/skill_store.py`
- `packages/agent/src/aiask_agent/financial_skill_templates.py`

The finance bundle in `skills/finance/` is separate from Agent runtime skills and AKShare MCP runtime skill contracts.

## Connectors

Agent connector APIs include:

- `/v1/connectors`
- `/v1/connectors/summary`
- `/v1/connectors/{connector_type}/{name}`
- `/v1/connectors/{connector_type}/{name}/test`

HTTP clients use the Agent connector endpoints. Keep connector failures structured and do not expose secret values.

## Tests

- `packages/agent/tests/test_mcp_client.py`
- `packages/agent/tests/test_native_full_parity.py`
- `packages/agent/tests/test_hermes_full_expanded_capabilities.py`
- `packages/agent/tests/test_connector_health.py`
