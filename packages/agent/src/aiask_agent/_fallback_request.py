from __future__ import annotations

import asyncio
import os
from typing import Any, Callable

from ._fallback_http import FallbackHTTPHandler
from .api_envelope import REMOVED_PREFIX, removed_route_payload
from .app.audit import _audited_runtime_tool_call
from .app.factory import FactoryControl
from .request_context import (
    request_context_payload as _request_context_payload,
    request_user_id_from_payload as _request_user_id_from_payload,
)
from .route_auth import (
    hermes_full_enabled as _hermes_full_enabled,
    is_loopback as _is_loopback,
    mode_error_status,
    token_matches,
)
from .runtime import AgentRuntime
from .server_http_utils import header_token as _header_token


class FallbackRequestHandler(FallbackHTTPHandler):
    """Per-request checks and auditing; the concrete server binds its own resources."""

    _resources: FactoryControl
    _build_full_runtime: Callable[[], AgentRuntime]

    def _reject_removed_desktop_route(self, path: str) -> bool:
        """Answer removed /v1/desktop/* paths centrally.

        The legacy server had ~40 individual desktop branches. Intercepting
        once here means no path can be missed, and the reply names the
        neutral route that replaced it instead of a bare 404.
        """
        if not str(path or "").startswith(f"{REMOVED_PREFIX}/") and path != REMOVED_PREFIX:
            return False
        self._send_json(404, removed_route_payload(path))
        return True

    def _api_authorized(self) -> bool:
        bind_host = str(self.server.server_address[0])
        if _is_loopback(bind_host):
            return True
        expected = str(os.getenv("AIASK_AGENT_API_TOKEN", "")).strip()
        if not expected:
            return False
        # header_token already falls back to Authorization: Bearer, which is
        # what the ASGI server reads, so both header forms work here.
        return token_matches(_header_token(self, "X-AIASK-Agent-Token"), expected)

    def _control_authorized(self) -> tuple[bool, str | None]:
        client_host = str(self.client_address[0])
        bind_host = str(self.server.server_address[0])
        if not _is_loopback(client_host) or not _is_loopback(bind_host):
            return False, "control endpoint is loopback only"
        expected = (
            str(os.getenv("AIASK_AGENT_CONTROL_TOKEN", "")).strip()
            or str(os.getenv("AIASK_LOCAL_CONTROL_TOKEN", "")).strip()
        )
        if not expected:
            return False, "control token is not configured"
        token = _header_token(self, "X-AIASK-Agent-Control-Token", "X-AIASK-Local-Control-Token")
        if not token_matches(token, expected):
            return False, "invalid control token"
        return True, None

    def _hermes_full_authorized(self) -> tuple[bool, str | None]:
        if not _hermes_full_enabled():
            return False, "AIASK native Hermes full mode is not enabled"
        return self._control_authorized()

    def _require_control(self) -> bool:
        authorized, reason = self._control_authorized()
        if not authorized:
            status = 503 if reason == "control token is not configured" else 401
            self._send_error_json(status, reason or "unauthorized", code="control_unauthorized")
        return authorized

    def _require_full(self) -> bool:
        authorized, reason = self._hermes_full_authorized()
        if not authorized:
            self._send_error_json(mode_error_status(reason), reason or "unauthorized", code="hermes_full_unauthorized")
        return authorized

    def _mode_runtime(self, payload: dict[str, Any]) -> tuple[AgentRuntime | None, str, tuple[bool, str | None]]:
        mode = str(payload.get("mode") or "finance_safe").strip() or "finance_safe"
        if mode == "finance_safe":
            return self._resources.runtime, mode, (True, None)
        if mode == "hermes_full":
            ok, reason = self._hermes_full_authorized()
            if not ok:
                return None, mode, (False, reason)
            return self._build_full_runtime(), mode, (True, None)
        return None, mode, (False, f"unsupported mode: {mode}")

    def _require_user_scope(self, requested_user_id: str | None) -> tuple[bool, str, int, str | None]:
        current_user_id = _request_user_id_from_payload({}, headers=self.headers)
        requested = str(requested_user_id or current_user_id or "local").strip() or "local"
        if requested != current_user_id:
            ok, reason = self._control_authorized()
            if not ok:
                status = 503 if reason == "control token is not configured" else 401
                return False, requested, status, reason or "cross-user access requires control token"
        return True, requested, 200, None

    def _event_batch_from_payload(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        context = _request_context_payload(payload, headers=self.headers)
        raw_events = payload.get("events")
        events = raw_events if isinstance(raw_events, list) else [payload]
        normalized: list[dict[str, Any]] = []
        for item in list(events or [])[:200]:
            if not isinstance(item, dict):
                continue
            event = {**context, **dict(item)}
            event.setdefault("user_id", context["user_id"])
            event.setdefault("session_id", context["session_id"])
            event.setdefault("run_id", context["run_id"])
            event.setdefault("trace_id", context["trace_id"])
            event.setdefault("source", context["source"])
            normalized.append(event)
        return normalized

    def _audited_tool_call(
        self,
        selected: AgentRuntime,
        tool_name: str,
        payload: dict[str, Any],
        *,
        metadata: dict[str, Any] | None = None,
        source_chain: list[str] | None = None,
        result_guard: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return asyncio.run(
            _audited_runtime_tool_call(
                selected,
                tool_name,
                dict(payload or {}),
                headers=self.headers,
                metadata=metadata,
                source_chain=source_chain,
                result_guard=result_guard,
            )
        )

    def _audited_desktop_tool_call(self, tool_name: str, payload: dict[str, Any], *, source_chain: list[str]) -> dict[str, Any]:
        tool = self._resources.runtime.tool_registry.get(tool_name)
        metadata = dict(getattr(tool, "metadata", {}) or {}) if tool else {}
        return asyncio.run(
            _audited_runtime_tool_call(
                self._resources.runtime,
                tool_name,
                dict(payload or {}),
                headers=self.headers,
                metadata=metadata,
                source_chain=source_chain,
            )
        )
