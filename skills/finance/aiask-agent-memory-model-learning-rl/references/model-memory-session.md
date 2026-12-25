# Model Providers, Memory, Sessions, And Runs

## Model Providers

Implementation:

- `packages/agent/src/aiask_agent/models/providers.py`
- `packages/agent/src/aiask_agent/model_client.py`

Current concepts include provider credentials/specs, usage accounting, OpenAI-compatible clients, mock client fallback, provider pools, fallback order, and error classification for auth, rate limit, timeout, network, and provider failures.

HTTP routes:

- `/v1/ai/status`
- `/v1/ai/smoke`
- `/v1/ai/models`

Do not expose raw API keys. Status output should describe configured/missing/provider IDs without secrets.

## Memory

Implementation:

- `packages/agent/src/aiask_agent/sessions/memory.py`
- `packages/agent/src/aiask_agent/sessions/memory_providers.py`

Tools:

- `agent_memory_save`
- `agent_memory_search`
- `agent_memory`
- `agent_memory_manage`

Memory stores financial/user/research content with user, symbol, strategy, topic, and content metadata. Keep durable backend behavior explicit and do not silently degrade semantic/external provider failures.

## Sessions, Runs, Events, And Search

Implementation:

- `packages/agent/src/aiask_agent/session_store.py`

HTTP routes:

- `/v1/workbench/summary`
- `/v1/runs`
- `/v1/hermes/sessions`
- `/v1/sessions/{session_id}/messages`
- `/v1/runs/{run_id}`
- `/v1/runs/{run_id}/events`
- `/v1/runs/{run_id}/events/stream`
- `/v1/search`

API consumers expect recent sessions, recent runs, normalized run events, approval markers, local profile/data-policy state, and resume-session behavior. Keep run event payloads stable and self-describing: this tree is backend-only, so consumers are API clients rather than an in-repo frontend.

## Tests

- `packages/agent/tests/test_ai_status_and_smoke.py`
- `packages/agent/tests/test_workbench_contracts.py`
- `packages/agent/tests/test_session_memory_todo.py`
