from __future__ import annotations

import asyncio
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import _fallback_catalog as catalog
from . import _fallback_history as history
from ._fallback_conversation import serve_conversation
from ._fallback_external import serve_mcp_read, serve_plugin_test
from ._fallback_request import FallbackRequestHandler
from .app.audit import read_only_tool_metadata
from .app.resources import build_app_resources
from .intents import IntentExecutor
from .models.settings import (
    ai_smoke_payload_for_runtime as _ai_smoke_payload_for_runtime,
    save_ai_config_for_runtime as _save_ai_config_for_runtime,
)
from .runtime import AgentRuntime
from .server_http_utils import read_json as _read_json, truthy as _truthy
from .tool_risk import read_only_desktop_result_guard


class _FallbackHandler(FallbackRequestHandler):
    def do_GET(self) -> None:
        runtime = self._resources.runtime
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
        runtime = self._resources.runtime
        path = urlparse(self.path).path
        if self._reject_removed_desktop_route(path):
            return
        if path.startswith("/v1/jobs/"):
            if not self._require_control():
                return
            job_id = path.rsplit("/", 1)[-1].strip()
            deleted = runtime.job_store.delete(job_id)
            self._send_json(200, {"id": job_id, "object": "job.deleted", "deleted": deleted})
            return
        if path.startswith("/v1/responses/"):
            if not self._require_control():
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
        runtime = self._resources.runtime
        path = urlparse(self.path).path
        if self._reject_removed_desktop_route(path):
            return
        try:
            payload = _read_json(self)
        except ValueError as exc:
            self._send_error_json(400, str(exc), code="invalid_request")
            return
        if path == "/v1/ai/config":
            if not self._require_control():
                return
            try:
                self._send_json(200, asyncio.run(_save_ai_config_for_runtime(runtime, payload)))
            except ValueError as exc:
                self._send_error_json(400, str(exc), code="invalid_request")
            return
        if path.startswith("/v1/jobs/"):
            if not self._require_control():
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

        if path in {"/v1/chat/completions", "/v1/responses"}:
            return serve_conversation(self, payload, chat=path == "/v1/chat/completions")
        if path.startswith("/v1/sessions/") and path.endswith(("/undo", "/archive")):
            return self._update_session(path, payload)
        if path.startswith("/v1/tools/"):
            return self._read_only_tool(path, payload)
        if path == "/v1/ai/smoke":
            if not self._api_authorized():
                self._send_error_json(401, "unauthorized", code="unauthorized")
                return
            self._send_json(200, asyncio.run(_ai_smoke_payload_for_runtime(self._resources.runtime, payload)))
            return
        if path == "/v1/jobs":
            return self._create_job(payload)
        if path == "/intents":
            if not self._require_control():
                return
            result = self._audited_desktop_tool_call(
                "agent_action_intent_create", payload, source_chain=["aiask_agent.server", "intent.api"]
            )
            self._send_json(200 if result.get("success") else 400, result)
            return
        if path.startswith("/v1/hermes/admin/tools/"):
            return self._admin_tool(path, payload)
        if path.startswith("/v1/jobs/") and path.endswith("/run"):
            if not self._require_control():
                return
            job_id = path.strip("/").split("/")[2]
            result = asyncio.run(self._resources.runtime.scheduler.run_job(job_id))
            self._send_json(200 if result.get("success") else 404, result)
            return
        if path.startswith("/v1/plugins/") and path.endswith("/test"):
            return serve_plugin_test(self, path, payload)
        if path == "/v1/mcp/resources/read":
            return serve_mcp_read(self, "resource", payload)
        if path == "/v1/mcp/prompts/get":
            return serve_mcp_read(self, "prompt", payload)
        if path.startswith("/intents/") and path.endswith(("/confirm", "/deny")):
            return self._decide_intent(path, payload)
        self._send_error_json(404, "not found", code="not_found")

    def _update_session(self, path: str, payload: dict[str, Any]) -> None:
        if not self._require_control():
            return
        runtime = self._resources.runtime
        parts = path.strip("/").split("/")
        session_id = parts[2] if len(parts) >= 3 else ""
        if path.endswith("/undo"):
            result = runtime.session_store.undo_last_turns(
                session_id,
                turns=payload.get("turns") or 1,
                reason=str(payload.get("reason") or "hermes_undo"),
                deleted_by=str(payload.get("deleted_by") or payload.get("user_id") or "control_token"),
            )
            self._send_json(200, {"object": "aiask.session_undo", "implementation": "aiask_native", **result})
            return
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

    def _create_job(self, payload: dict[str, Any]) -> None:
        if not self._require_control():
            return
        runtime = self._resources.runtime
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

    def _decide_intent(self, path: str, payload: dict[str, Any]) -> None:
        if not self._require_control():
            return
        intent_id = path.split("/")[2]
        executor = self._resources.intent_executor
        if path.endswith("/confirm"):
            result = asyncio.run(executor.confirm(intent_id))
        else:
            result = asyncio.run(executor.deny(intent_id, reason=payload.get("reason")))
        self._send_json(200 if result.get("success") else 409, result)

    def _read_only_tool(self, path: str, payload: dict[str, Any]) -> None:
        runtime = self._resources.runtime
        if not self._api_authorized():
            self._send_error_json(401, "unauthorized", code="unauthorized")
            return
        tool_name = path.rsplit("/", 1)[-1].strip()
        metadata = read_only_tool_metadata(runtime, tool_name)
        if metadata is None:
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

    def _admin_tool(self, path: str, payload: dict[str, Any]) -> None:
        if not self._require_full():
            return
        tool_name = path.rsplit("/", 1)[-1].strip()
        selected = self._build_full_runtime()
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


def build_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    runtime: AgentRuntime | None = None,
    intent_executor: IntentExecutor | None = None,
) -> ThreadingHTTPServer:
    factory = build_app_resources(runtime, intent_executor)
    runtime = factory.runtime
    full_runtime_manager = factory.full_runtime_manager
    _build_native_full_runtime = full_runtime_manager.build
    cleanup = ExitStack()
    cleanup.callback(runtime.close)
    cleanup.callback(full_runtime_manager.close)

    class AIASKAgentHTTPServer(ThreadingHTTPServer):
        def server_close(self) -> None:
            try:
                cleanup.close()
            finally:
                super().server_close()

    class AIASKAgentHandler(_FallbackHandler):
        _resources = factory
        _build_full_runtime = staticmethod(_build_native_full_runtime)

    try:
        # Legacy HTTP has no ASGI lifespan. Configure after loading the app
        # environment and before binding a socket or serving any database tool.
        from akshare_mcp.runtime import configure_local_strategy_factory_runtime

        configure_local_strategy_factory_runtime()
        return AIASKAgentHTTPServer((host, int(port)), AIASKAgentHandler)
    except BaseException:
        cleanup.close()  # Also safe when HTTPServer already closed after a bind failure.
        raise
