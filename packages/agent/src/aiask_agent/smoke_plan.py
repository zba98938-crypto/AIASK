"""Describe offline and live checks using the active Agent interpreter."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from typing import Any

DEFAULT_ENDPOINT = "http://127.0.0.1:8765"
SCRIPT = "scripts/ops/live_readiness_smoke.py"

SMOKE_CHECKS: tuple[dict[str, Any], ...] = (
    {"name": "health", "method": "GET", "path": "/health/detailed"},
    {"name": "tools", "method": "GET", "path": "/v1/tools"},
    {"name": "financial_readiness", "method": "GET", "path": "/v1/financial-system/readiness"},
    {"name": "workbench_summary", "method": "GET", "path": "/v1/workbench/summary?session_limit=5&run_limit=5"},
    {"name": "memory_status", "method": "GET", "path": "/v1/settings/status"},
    {"name": "session_search", "method": "GET", "path": "/v1/search?query=AIASK&limit=5"},
    {"name": "memory_search", "method": "POST", "path": "/v1/tools/agent_memory_search"},
    {"name": "mcp_servers", "method": "GET", "path": "/v1/mcp/servers?all=true"},
    {"name": "mcp_tools", "method": "GET", "path": "/v1/mcp/tools?all=true"},
    {"name": "financial_manager_catalog", "method": "GET", "path": "/v1/finance/manager/catalog"},
    {"name": "financial_manager_query", "method": "POST", "path": "/v1/finance/manager/query"},
    {"name": "data_status", "method": "GET", "path": "/v1/data/status?codes=600519,000001&max_stale_days=5"},
    {"name": "factory_status", "method": "POST", "path": "/v1/tools/agent_factory_status", "observes": ["success", "runtime_enabled", "event_runtime_mode", "daily_run_count", "cycle_count"]},
    {"name": "market_temperature_cache", "method": "POST", "path": "/v1/tools/agent_market_temperature_cache_readiness", "observes": ["ready", "status", "blockers", "warnings"]},
    {"name": "market_temperature_forward_validation", "method": "POST", "path": "/v1/tools/agent_market_temperature_forward_validation", "observes": ["benchmark_status", "quality_status", "warnings", "sample_count"]},
    {"name": "quant_research", "method": "POST", "path": "/v1/finance/quant/research-runs"},
)


def smoke_plan(endpoint: str = DEFAULT_ENDPOINT) -> dict:
    render = subprocess.list2cmdline if os.name == "nt" else shlex.join
    base = [sys.executable, SCRIPT]
    offline = [*base, "--self-test", "--pretty"]
    live = [*base, "--endpoint", endpoint, "--pretty"]
    return {
        "script": SCRIPT,
        "working_directory": ".",
        "self_test_argv": offline,
        "self_test_command": render(offline),
        "live_argv": live,
        "live_command": render(live),
        "environment_note": "Run from the project root with packages/agent and its FastAPI/pandas dependencies installed.",
        "checks": [dict(item) for item in SMOKE_CHECKS],
    }
