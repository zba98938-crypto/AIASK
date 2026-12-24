from __future__ import annotations

import asyncio
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import _fallback_catalog as catalog
from . import _fallback_history as history
from ._fallback_request import FallbackRequestHandler
from .app.audit import _is_read_only_desktop_tool, _metadata_allows_read_only_desktop_call
from .app.resources import build_app_resources
from .intents import IntentExecutor
from .mcp_client import MCPAggregator
from .mcp_payloads import mcp_action_error_payload as _mcp_action_error_payload
from .models.responses import (
    chat_completion_payload as _chat_completion_payload,
    messages_from_responses_payload as _messages_from_responses_payload,
    responses_payload as _responses_payload,
)
from .models.settings import (
    ai_smoke_payload_for_runtime as _ai_smoke_payload_for_runtime,
    save_ai_config_for_runtime as _save_ai_config_for_runtime,
)
from .plugin_payloads import (
    plugin_self_test_payload as _plugin_self_test_payload,
    plugin_tools as _plugin_tools,
    public_plugin_test_payload as _public_plugin_test_payload,
)
from .plugin_runtime import NativePluginManager, _safe_slug
from .runtime import AgentRuntime
from .server_http_utils import read_json as _read_json, truthy as _truthy
from .tool_risk import read_only_desktop_result_guard


def build_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    runtime: AgentRuntime | None = None,
    intent_executor: IntentExecutor | None = None,
) -> ThreadingHTTPServer:
    factory = build_app_resources(runtime, intent_executor)
    runtime = factory.runtime
    intent_executor = factory.intent_executor
    full_runtime_manager = factory.full_runtime_manager
    _build_native_full_runtime = full_runtime_manager.build

    class AIASKAgentHTTPServer(ThreadingHTTPServer):
        def server_close(self) -> None:
            try:
                try:
                    full_runtime_manager.close()
                finally:
                    runtime.close()
            finally:
                super().server_close()

    class AIASKAgentHandler(FallbackRequestHandler):
        _resources = factory
        _build_full_runtime = staticmethod(_build_native_full_runtime)

        def do_GET(self) -> None:
            parsed_url = urlparse(self.path)
            path = parsed_url.path
            query = parse_qs(parsed_url.query)
            if self._reject_removed_desktop_route(path):
                return
            # WebSocket 仅 ASGI 模式可用;legacy-http 下优雅降级,避免前端无限重连 404
            if path == "/ws" or self.headers.get("upgrade", "").lower() == "websocket":
                self._send_json(
                    426,
                    {
                        "error": "WebSocket requires ASGI mode",
                        "detail": "Restart aiask-agent without --legacy-http to enable /ws",
                        "object": "aiask.ws_unavailable",
                    },
                )
                return
            # Each group returns True only after it has answered the request.
            if catalog.serve_status(self, path):
                return
            if catalog.serve_user_activity(self, path, query):
                return
            if catalog.serve_hermes(self, path, query):
                return
            if catalog.serve_catalog(self, path, query):
                return
            if history.serve_records(self, path, query):
                return
            if history.serve_sessions(self, path, query):
                return
            if history.serve_runs(self, path, query):
                return
            if history.serve_jobs_and_intents(self, path, query):
                return
            if path.startswith("/intents/"):
                if not self._api_authorized():
                    self._send_error_json(401, "unauthorized", code="unauthorized")
                    return
                intent_id = path.split("/")[2] if len(path.split("/")) > 2 else ""
                result = asyncio.run(
                    runtime.tool_registry.call_tool("agent_action_intent_get", {"intent_id": intent_id})
                )
                self._send_json(200 if result.get("success") else 404, result)
                return
            if path.startswith("/v1/responses/"):
                if not self._api_authorized():
                    self._send_error_json(401, "unauthorized", code="unauthorized")
                    return
                response_id = path.rsplit("/", 1)[-1].strip()
                payload = runtime.session_store.get_response(response_id)
                if payload is None:
                    self._send_error_json(404, f"response not found: {response_id}", code="not_found")
                    return
                self._send_json(200, {"object": "response", **payload})
                return
            self._send_error_json(404, "not found", code="not_found")

        def do_DELETE(self) -> None:
            path = urlparse(self.path).path
            if self._reject_removed_desktop_route(path):
                return
            if path.startswith("/v1/jobs/"):
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                job_id = path.rsplit("/", 1)[-1].strip()
                deleted = runtime.job_store.delete(job_id)
                self._send_json(200, {"id": job_id, "object": "job.deleted", "deleted": deleted})
                return
            if path.startswith("/v1/responses/"):
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                response_id = path.rsplit("/", 1)[-1].strip()
                deleted = runtime.session_store.delete_response(response_id)
                self._send_json(200, {"id": response_id, "object": "response.deleted", "deleted": deleted})
                return
            if not self._api_authorized():
                self._send_error_json(401, "unauthorized", code="unauthorized")
                return
            self._send_error_json(404, "not found", code="not_found")

        def do_PATCH(self) -> None:
            path = urlparse(self.path).path
            if self._reject_removed_desktop_route(path):
                return
            try:
                payload = _read_json(self)
            except ValueError as exc:
                self._send_error_json(400, str(exc), code="invalid_request")
                return
            if path == "/v1/ai/config":
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                try:
                    self._send_json(200, asyncio.run(_save_ai_config_for_runtime(runtime, payload)))
                except ValueError as exc:
                    self._send_error_json(400, str(exc), code="invalid_request")
                return
            if path.startswith("/v1/jobs/"):
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                job_id = path.rsplit("/", 1)[-1].strip()
                job = runtime.job_store.update(job_id, **payload)
                if not job:
                    self._send_error_json(404, f"job not found: {job_id}", code="not_found")
                    return
                self._send_json(200, {"object": "job", **job})
                return
            if not self._api_authorized():
                self._send_error_json(401, "unauthorized", code="unauthorized")
                return
            self._send_error_json(404, "not found", code="not_found")

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if self._reject_removed_desktop_route(path):
                return
            try:
                payload = _read_json(self)
            except ValueError as exc:
                self._send_error_json(400, str(exc), code="invalid_request")
                return

            if path == "/v1/chat/completions":
                if not self._api_authorized():
                    self._send_error_json(401, "unauthorized", code="unauthorized")
                    return
                messages = payload.get("messages")
                if not isinstance(messages, list):
                    self._send_error_json(400, "messages must be an array", code="invalid_request")
                    return
                selected_runtime, mode, auth = self._mode_runtime(payload)
                if not auth[0] or selected_runtime is None:
                    status = 503 if auth[1] in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
                    self._send_error_json(status, auth[1] or "unauthorized", code="mode_unauthorized")
                    return
                model = str(payload.get("model") or selected_runtime.model)
                try:
                    result = asyncio.run(
                        selected_runtime.run(
                            [dict(item) for item in messages if isinstance(item, dict)],
                            session_id=payload.get("session_id") or self.headers.get("X-AIASK-Session-Id"),
                            user_id=payload.get("user_id") or self.headers.get("X-AIASK-User-Id"),
                            stream=bool(payload.get("stream", False)),
                        )
                    )
                except Exception as exc:
                    self._send_error_json(500, str(exc), code="agent_error")
                    return
                if bool(payload.get("stream", False)):
                    self._send_chat_completion_sse(result, model=model)
                    return
                response_payload = _chat_completion_payload(result, model=model)
                response_payload["aiask"]["mode"] = mode
                self._send_json(200, response_payload)
                return

            if path == "/v1/responses":
                if not self._api_authorized():
                    self._send_error_json(401, "unauthorized", code="unauthorized")
                    return
                messages = _messages_from_responses_payload(payload)
                selected_runtime, mode, auth = self._mode_runtime(payload)
                if not auth[0] or selected_runtime is None:
                    status = 503 if auth[1] in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
                    self._send_error_json(status, auth[1] or "unauthorized", code="mode_unauthorized")
                    return
                model = str(payload.get("model") or selected_runtime.model)
                try:
                    result = asyncio.run(
                        selected_runtime.run(
                            messages,
                            session_id=payload.get("session_id") or self.headers.get("X-AIASK-Session-Id"),
                            user_id=payload.get("user_id") or self.headers.get("X-AIASK-User-Id"),
                            stream=bool(payload.get("stream", False)),
                        )
                    )
                except Exception as exc:
                    self._send_error_json(500, str(exc), code="agent_error")
                    return
                if bool(payload.get("stream", False)):
                    self._send_response_sse(result, model=model)
                    return
                response_payload = _responses_payload(result, model=model)
                response_payload["metadata"]["mode"] = mode
                self._send_json(200, response_payload)
                return

            if path.startswith("/v1/sessions/") and path.endswith("/undo"):
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                parts = path.strip("/").split("/")
                session_id = parts[2] if len(parts) >= 3 else ""
                result = runtime.session_store.undo_last_turns(
                    session_id,
                    turns=payload.get("turns") or 1,
                    reason=str(payload.get("reason") or "hermes_undo"),
                    deleted_by=str(payload.get("deleted_by") or payload.get("user_id") or "control_token"),
                )
                self._send_json(200, {"object": "aiask.session_undo", "implementation": "aiask_native", **result})
                return

            if path.startswith("/v1/sessions/") and path.endswith("/archive"):
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                parts = path.strip("/").split("/")
                session_id = parts[2] if len(parts) >= 3 else ""
                try:
                    result = runtime.session_store.set_session_archived(
                        session_id,
                        archived=_truthy(payload.get("archived", True)),
                        reason=str(payload.get("reason") or "desktop archive"),
                        actor=str(payload.get("actor") or payload.get("user_id") or "control_token"),
                    )
                except FileNotFoundError as exc:
                    self._send_error_json(404, str(exc), code="not_found")
                    return
                self._send_json(200, {"object": "aiask.session_archive", "implementation": "aiask_native", **result})
                return

            if path.startswith("/v1/tools/"):
                if not self._api_authorized():
                    self._send_error_json(401, "unauthorized", code="unauthorized")
                    return
                tool_name = path.rsplit("/", 1)[-1].strip()
                tool = runtime.tool_registry.get(tool_name)
                metadata = dict(getattr(tool, "metadata", {}) or {}) if tool else {}
                if not _metadata_allows_read_only_desktop_call(metadata, tool_name) and not _is_read_only_desktop_tool(tool_name):
                    self._send_error_json(
                        403,
                        f"tool is not available through the read-only desktop API: {tool_name}",
                        code="tool_forbidden",
                    )
                    return
                result = self._audited_tool_call(
                    runtime,
                    tool_name,
                    payload,
                    metadata=metadata,
                    source_chain=["aiask_agent.server", "desktop.read_only_tool"],
                    result_guard=read_only_desktop_result_guard,
                )
                self._send_json(200, result)
                return

            if path == "/v1/ai/smoke":
                if not self._api_authorized():
                    self._send_error_json(401, "unauthorized", code="unauthorized")
                    return
                self._send_json(200, asyncio.run(_ai_smoke_payload_for_runtime(runtime, payload)))
                return

            if path == "/v1/jobs":
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                try:
                    job = runtime.job_store.create(
                        name=str(payload.get("name") or ""),
                        prompt=str(payload.get("prompt") or ""),
                        schedule=payload.get("schedule"),
                        interval_seconds=payload.get("interval_seconds"),
                        toolset=str(payload.get("toolset") or "finance_safe"),
                        enabled=bool(payload.get("enabled", True)),
                        payload={key: payload.get(key) for key in ("script", "skills", "silent_pattern") if key in payload},
                    )
                except Exception as exc:
                    self._send_error_json(400, str(exc), code="invalid_request")
                    return
                self._send_json(201, {"object": "job", **job})
                return

            if path == "/intents":
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                result = self._audited_desktop_tool_call(
                    "agent_action_intent_create",
                    payload,
                    source_chain=["aiask_agent.server", "intent.api"],
                )
                self._send_json(200 if result.get("success") else 400, result)
                return

            if path.startswith("/v1/hermes/admin/tools/"):
                ok, reason = self._hermes_full_authorized()
                if not ok:
                    status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
                    self._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
                    return
                tool_name = path.rsplit("/", 1)[-1].strip()
                selected = _build_native_full_runtime()
                tool = selected.tool_registry.get(tool_name)
                metadata = dict(getattr(tool, "metadata", {}) or {}) if tool else {}
                result = self._audited_tool_call(
                    selected,
                    tool_name,
                    payload,
                    metadata=metadata,
                    source_chain=["aiask_agent.server", "hermes.admin_tool"],
                )
                status = 200 if result.get("success") or result.get("error_code") == "ACTION_INTENT_REQUIRED" else 400
                self._send_json(status, result)
                return

            if path.startswith("/v1/jobs/") and path.endswith("/run"):
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                job_id = path.strip("/").split("/")[2]
                result = asyncio.run(runtime.scheduler.run_job(job_id))
                self._send_json(200 if result.get("success") else 404, result)
                return

            if path.startswith("/v1/plugins/") and path.endswith("/test"):
                ok, reason = self._hermes_full_authorized()
                if not ok:
                    status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
                    self._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
                    return
                parts = path.strip("/").split("/")
                if len(parts) >= 6 and parts[3] == "tools":
                    name = parts[2]
                    tool = parts[4]
                    manager = NativePluginManager()
                    plugin = manager.get(name)
                    if not plugin:
                        self._send_error_json(404, f"plugin not found: {name}", code="not_found")
                        return
                    if str(tool or "").strip().lower() in {"", "__manifest__", "manifest", "self-test", "self_test"}:
                        self._send_json(200, _plugin_self_test_payload(plugin, name))
                        return
                    plugin_name = _safe_slug(str(plugin.get("name") or name)).replace("-", "_")
                    wrapped = f"agent_plugin_{plugin_name}_{_safe_slug(tool).replace('-', '_')}"
                    collisions = [
                        dict(definition)
                        for item in list(manager.tool_name_collisions() or [])
                        if str(item.get("name") or "") == wrapped
                        for definition in list(item.get("definitions") or [])
                    ]
                    if collisions:
                        self._send_json(
                            200,
                            _public_plugin_test_payload(
                                object_name="plugin.tool_test",
                                success=False,
                                data={
                                    "plugin": str(plugin.get("name") or name),
                                    "tool": tool,
                                    "wrapped_name": wrapped,
                                    "collisions": collisions,
                                    "configured": False,
                                },
                                error=f"plugin tool wrapper name collision for {wrapped}",
                                error_code="PLUGIN_TOOL_NAME_COLLISION",
                            ),
                        )
                        return
                    full = _build_native_full_runtime()
                    if full.tool_registry.get(wrapped) is None:
                        self._send_json(
                            200,
                            _public_plugin_test_payload(
                                object_name="plugin.tool_test",
                                success=False,
                                data={
                                    "plugin": str(plugin.get("name") or name),
                                    "tool": tool,
                                    "available_tools": [str(item.get("name") or "") for item in _plugin_tools(plugin)],
                                    "configured": False,
                                },
                                error=f"plugin tool is not configured: {wrapped}",
                                error_code="PLUGIN_TOOL_NOT_CONFIGURED",
                            ),
                        )
                        return
                    result = asyncio.run(full.tool_registry.call_tool(wrapped, payload))
                    self._send_json(
                        200,
                        _public_plugin_test_payload(
                            object_name="plugin.tool_test",
                            success=result.get("success") is not False,
                            data=result.get("data"),
                            error=result.get("error"),
                            error_code=result.get("error_code"),
                        ),
                    )
                    return
                if len(parts) >= 6 and parts[3] == "commands":
                    name = parts[2]
                    command = parts[4]
                    manager = NativePluginManager()
                    plugin = manager.get(name)
                    if not plugin:
                        self._send_json(
                            200,
                            _public_plugin_test_payload(
                                object_name="plugin.command_test",
                                success=False,
                                data={"plugin": name, "command": command, "configured": False},
                                error=f"plugin not found: {name}",
                                error_code="PLUGIN_COMMAND_NOT_CONFIGURED",
                            ),
                        )
                        return
                    plugin_name = _safe_slug(str(plugin.get("name") or name)).replace("-", "_")
                    wrapped = f"agent_plugin_{plugin_name}_command_{_safe_slug(command).replace('-', '_')}"
                    collisions = [
                        dict(definition)
                        for item in list(manager.tool_name_collisions() or [])
                        if str(item.get("name") or "") == wrapped
                        for definition in list(item.get("definitions") or [])
                    ]
                    if collisions:
                        self._send_json(
                            200,
                            _public_plugin_test_payload(
                                object_name="plugin.command_test",
                                success=False,
                                data={
                                    "plugin": name,
                                    "command": command,
                                    "wrapped_name": wrapped,
                                    "collisions": collisions,
                                    "configured": False,
                                },
                                error=f"plugin command wrapper name collision for {wrapped}",
                                error_code="PLUGIN_COMMAND_NAME_COLLISION",
                            ),
                        )
                        return
                    full = _build_native_full_runtime()
                    if full.tool_registry.get(wrapped) is None:
                        self._send_json(
                            200,
                            _public_plugin_test_payload(
                                object_name="plugin.command_test",
                                success=False,
                                data={"plugin": name, "command": command, "configured": False},
                                error=f"plugin command is not configured: {wrapped}",
                                error_code="PLUGIN_COMMAND_NOT_CONFIGURED",
                            ),
                        )
                        return
                    result = asyncio.run(full.tool_registry.call_tool(wrapped, payload))
                    self._send_json(
                        200,
                        _public_plugin_test_payload(
                            object_name="plugin.command_test",
                            success=result.get("success") is not False,
                            data=result.get("data"),
                            error=result.get("error"),
                            error_code=result.get("error_code"),
                        ),
                    )
                    return

            if path == "/v1/mcp/resources/read":
                ok, reason = self._hermes_full_authorized()
                if not ok:
                    status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
                    self._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
                    return
                server_name = str(payload.get("server") or "")
                try:
                    self._send_json(
                        200,
                        {
                            "object": "mcp.resource",
                            "success": True,
                            "data": asyncio.run(MCPAggregator().read_resource(server_name, str(payload.get("uri") or ""))),
                            "error": None,
                        },
                    )
                except Exception as exc:
                    self._send_json(200, _mcp_action_error_payload(action="resource", server_name=server_name, exc=exc))
                return

            if path == "/v1/mcp/prompts/get":
                ok, reason = self._hermes_full_authorized()
                if not ok:
                    status = 503 if reason in {"control token is not configured", "AIASK native Hermes full mode is not enabled"} else 401
                    self._send_error_json(status, reason or "unauthorized", code="hermes_full_unauthorized")
                    return
                server_name = str(payload.get("server") or "")
                try:
                    self._send_json(
                        200,
                        {
                            "object": "mcp.prompt",
                            "success": True,
                            "data": asyncio.run(
                                MCPAggregator().get_prompt(
                                    server_name,
                                    str(payload.get("prompt") or payload.get("name") or ""),
                                    dict(payload.get("arguments") or {}),
                                )
                            ),
                            "error": None,
                        },
                    )
                except Exception as exc:
                    self._send_json(200, _mcp_action_error_payload(action="prompt", server_name=server_name, exc=exc))
                return

            if path.startswith("/intents/") and path.endswith("/confirm"):
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                intent_id = path.split("/")[2]
                result = asyncio.run(intent_executor.confirm(intent_id))
                self._send_json(200 if result.get("success") else 409, result)
                return

            if path.startswith("/intents/") and path.endswith("/deny"):
                ok, reason = self._control_authorized()
                if not ok:
                    status = 503 if reason == "control token is not configured" else 401
                    self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
                    return
                intent_id = path.split("/")[2]
                result = asyncio.run(intent_executor.deny(intent_id, reason=payload.get("reason")))
                self._send_json(200 if result.get("success") else 409, result)
                return

            self._send_error_json(404, "not found", code="not_found")

    return AIASKAgentHTTPServer((host, int(port)), AIASKAgentHandler)
