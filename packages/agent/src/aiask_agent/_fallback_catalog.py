from __future__ import annotations

import asyncio
import os

from ._fallback_request import FallbackRequestHandler
from .acp import ACPManager
from .capabilities import HERMES_BASELINE, HERMES_BASELINE_VERSION, HERMES_RELEASE_TAG, parity_summary
from .capabilities.skill_store import SkillStore
from .gateway import ADAPTERS
from .hermes_payloads import (
    parity_live_evidence as _parity_live_evidence,
    redact_required_env as _redact_required_env,
)
from .mcp_client import MCPAggregator
from .models.providers import ModelProviderRegistry, ProviderUsageStore
from .models.settings import (
    ai_config_payload_for_runtime as _ai_config_payload_for_runtime,
    ai_models_payload_for_runtime as _ai_models_payload_for_runtime,
    ai_status_payload_for_runtime as _ai_status_payload_for_runtime,
)
from .route_auth import hermes_full_enabled as _hermes_full_enabled
from .routes.tools_catalog import build_tool_catalog_payload
from .security import SecurityScanner
from .server_http_utils import query_bool as _query_bool
from .sessions.memory_providers import MemoryProviderManager
from .sessions.runs import _handoff_queue_payload, _session_resume_context_payload, _session_summary_payload
from .skill_packs import SkillPackManager
from .tools.policy import GENERAL_FULL_TOOLSET


def serve_status(handler: FallbackRequestHandler, path: str) -> bool:
    runtime = handler._resources.runtime
    full_runtime_manager = handler._resources.full_runtime_manager
    if path == "/health":
        handler._send_json(
            200,
            {
                "status": "ok",
                "service": "aiask-agent",
                "host": handler.server.server_address[0],
                "port": handler.server.server_address[1],
            },
        )
        return True
    if path == "/health/detailed":
        parity_names = (
            handler._build_full_runtime().tool_registry.names()
            if _hermes_full_enabled()
            else runtime.tool_registry.names()
        )
        parity = parity_summary(parity_names, env=dict(os.environ), gateway_adapters=ADAPTERS.keys())
        handler._send_json(
            200,
            {
                "status": "ok",
                "service": "aiask-agent",
                "host": handler.server.server_address[0],
                "port": handler.server.server_address[1],
                "runtime": {
                    "model": runtime.model,
                    "max_iterations": runtime.max_iterations,
                    "model_timeout_seconds": runtime.model_timeout_seconds,
                    "tool_timeout_seconds": runtime.tool_timeout_seconds,
                },
                "tools": {
                    "count": len(runtime.tool_registry.names()),
                    "names": runtime.tool_registry.names(),
                    "toolset": runtime.tool_registry.policy_engine.toolset,
                },
                "hermes": {
                    "mode": "aiask_native",
                    "full_mode_enabled": _hermes_full_enabled(),
                    "full_mode_active": full_runtime_manager.active(),
                    "parity": _redact_required_env(
                        parity,
                        redact_sensitive_names=True,
                    ),
                    "live_evidence": _redact_required_env(_parity_live_evidence(parity), redact_sensitive_names=True),
                },
                "control": {
                    "loopback_only": True,
                    "token_configured": bool(
                        str(os.getenv("AIASK_AGENT_CONTROL_TOKEN", "")).strip()
                        or str(os.getenv("AIASK_LOCAL_CONTROL_TOKEN", "")).strip()
                    ),
                },
            },
        )
        return True
    if path == "/v1/hermes/status":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        handler._send_json(
            200,
            {
                "object": "aiask.hermes_status",
                "implementation": "aiask_native",
                "baseline": HERMES_BASELINE,
                "baseline_version": HERMES_BASELINE_VERSION,
                "baseline_release_tag": HERMES_RELEASE_TAG,
                "embedded_vendor_runtime": False,
                "full_mode_enabled": _hermes_full_enabled(),
                "full_mode_active": full_runtime_manager.active(),
                "parity": parity_summary(
                    full_runtime_manager.current().tool_registry.names() if full_runtime_manager.active() else runtime.tool_registry.names(),
                    env=dict(os.environ),
                    gateway_adapters=ADAPTERS.keys(),
                ),
                "providers": ModelProviderRegistry(usage_store=ProviderUsageStore(runtime.session_store.path)).status(),
                "memory": MemoryProviderManager(path=runtime.session_store.path).status(),
                "acp": ACPManager(mcp=MCPAggregator()).status(),
                "security": SecurityScanner(policy=runtime.tool_registry.policy_engine.policy).status(),
                "skill_packs": SkillPackManager(skill_store=SkillStore()).status(),
            },
        )
        return True
    if path == "/v1/capabilities/parity":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        selected = handler._build_full_runtime() if _hermes_full_enabled() else runtime
        handler._send_json(200, parity_summary(selected.tool_registry.names(), env=dict(os.environ), gateway_adapters=ADAPTERS.keys()))
        return True
    return False


def serve_user_activity(handler: FallbackRequestHandler, path: str, query: dict[str, list[str]]) -> bool:
    runtime = handler._resources.runtime
    # Neutral user-scoped reads. These moved off /v1/desktop/* with the
    # rest of the facade; they stay here because the legacy server is a
    # supported transport and dropping them would remove capability
    # rather than relocate it.
    if path == "/v1/users/analytics/summary":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        requested_user_id = (query.get("user_id") or [""])[0].strip() or None
        if requested_user_id is None:
            ok, reason = handler._control_authorized()
            if not ok:
                status = 503 if reason == "control token is not configured" else 401
                handler._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                return True
        else:
            ok, requested_user_id, status, reason = handler._require_user_scope(requested_user_id)
            if not ok:
                handler._send_error_json(status, reason or "unauthorized", code="user_scope_forbidden")
                return True
        limit = max(1, min(int((query.get("limit") or ["20"])[0] or 20), 100))
        handler._send_json(200, runtime.session_store.analytics_summary(user_id=requested_user_id, limit=limit))
        return True
    if path.startswith("/v1/users/") and path.endswith("/activity"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        ok, requested_user_id, status, reason = handler._require_user_scope(path.split("/")[3])
        if not ok:
            handler._send_error_json(status, reason or "unauthorized", code="user_scope_forbidden")
            return True
        limit = max(1, min(int((query.get("limit") or ["20"])[0] or 20), 100))
        handler._send_json(
            200,
            runtime.session_store.user_activity_summary(user_id=requested_user_id, limit=limit),
        )
        return True
    return False


def serve_hermes(handler: FallbackRequestHandler, path: str, query: dict[str, list[str]]) -> bool:
    runtime = handler._resources.runtime
    intent_executor = handler._resources.intent_executor
    if path == "/v1/hermes/toolsets":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        handler._send_json(
            200,
            {
                "object": "list",
                "active": "finance_safe",
                "data": [
                    {"name": "finance_safe", "implementation": "aiask_native", "default": True},
                    {
                        "name": "hermes_full",
                        "implementation": "aiask_native",
                        "enabled": _hermes_full_enabled(),
                        "toolset": GENERAL_FULL_TOOLSET,
                    },
                ],
            },
        )
        return True
    if path == "/v1/hermes/config":
        ok, reason = handler._hermes_full_authorized()
        if not ok:
            status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
            handler._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
            return True
        full = handler._build_full_runtime()
        handler._send_json(
            200,
            {
                "object": "aiask.hermes_config",
                "home": os.getenv("AIASK_AGENT_HOME", ""),
                "toolset": full.tool_registry.policy_engine.toolset,
                "workspace_roots": list(full.tool_registry.policy_engine.policy.workspace_roots),
                "secrets_redacted": True,
            },
        )
        return True
    if path == "/v1/hermes/tools":
        ok, reason = handler._hermes_full_authorized()
        if not ok:
            status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
            handler._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
            return True
        full = handler._build_full_runtime()
        handler._send_json(200, build_tool_catalog_payload(full, implementation="aiask_native"))
        return True
    if path == "/v1/hermes/handoffs":
        ok, reason = handler._hermes_full_authorized()
        if not ok:
            status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
            handler._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
            return True
        handler._send_json(
            200,
            _handoff_queue_payload(
                runtime,
                user_id=(query.get("user_id") or [None])[0],
                session_id=(query.get("session_id") or [None])[0],
                status=(query.get("status") or [None])[0],
                limit=int((query.get("limit") or ["100"])[0]),
                include_completed=_query_bool(query, "include_completed"),
            ),
        )
        return True
    if path.startswith("/v1/hermes/sessions/") and path.endswith("/resume-context"):
        ok, reason = handler._hermes_full_authorized()
        if not ok:
            status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
            handler._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
            return True
        parts = path.strip("/").split("/")
        session_id = parts[3] if len(parts) >= 4 else ""
        try:
            handler._send_json(200, _session_resume_context_payload(runtime, session_id, intent_store=intent_executor.store))
        except FileNotFoundError as exc:
            handler._send_error_json(404, str(exc), code="not_found")
        return True
    if path == "/v1/hermes/sessions":
        ok, reason = handler._hermes_full_authorized()
        if not ok:
            status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
            handler._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
            return True
        handler._send_json(
            200,
            {
                "object": "list",
                "implementation": "aiask_native",
                "data": _session_summary_payload(
                    runtime,
                    intent_store=intent_executor.store,
                    user_id=(query.get("user_id") or [None])[0],
                    limit=int((query.get("limit") or ["100"])[0]),
                    include_archived=_query_bool(query, "include_archived"),
                ),
                "include_archived": _query_bool(query, "include_archived"),
            },
        )
        return True
    return False


def serve_catalog(handler: FallbackRequestHandler, path: str, query: dict[str, list[str]]) -> bool:
    runtime = handler._resources.runtime
    if path == "/v1/tools":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        handler._send_json(200, build_tool_catalog_payload(runtime))
        return True
    if path == "/v1/ai/status":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        handler._send_json(200, _ai_status_payload_for_runtime(runtime))
        return True
    if path == "/v1/ai/config":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        handler._send_json(200, _ai_config_payload_for_runtime(runtime))
        return True
    if path == "/v1/ai/models":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        handler._send_json(200, asyncio.run(_ai_models_payload_for_runtime(runtime)))
        return True
    if path == "/v1/toolsets":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        current = runtime.tool_registry.policy_engine.policy
        handler._send_json(
            200,
            {
                "object": "list",
                "active": current.toolset,
                "general_tools_enabled": current.general_tools_enabled,
                "workspace_roots": list(current.workspace_roots),
                "data": [
                    {"name": "finance_safe", "default": current.toolset == "finance_safe"},
                    {
                        "name": GENERAL_FULL_TOOLSET,
                        "enabled": current.toolset == GENERAL_FULL_TOOLSET and current.general_tools_enabled,
                    },
                ],
            },
        )
        return True
    if path == "/v1/mcp/servers":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        include_all = _query_bool(query, "all")
        handler._send_json(200, {"object": "list", "data": MCPAggregator().servers_summary(include_all=include_all)})
        return True
    if path in {"/v1/mcp/tools", "/v1/mcp/resources", "/v1/mcp/prompts", "/v1/mcp/oauth_status"}:
        ok, reason = handler._hermes_full_authorized()
        if not ok:
            status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
            handler._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
            return True
        include_all = _query_bool(query, "all")
        mcp = MCPAggregator()
        if path == "/v1/mcp/tools":
            data = mcp.tools_summary(include_all=include_all)
        elif path == "/v1/mcp/resources":
            data = mcp.resources_summary(include_all=include_all)
        elif path == "/v1/mcp/prompts":
            data = mcp.prompts_summary(include_all=include_all)
        else:
            data = mcp.oauth_status(include_all=include_all)
        handler._send_json(200, {"object": "list", "data": data})
        return True
    return False
