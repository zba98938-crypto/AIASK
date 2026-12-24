from __future__ import annotations

import os
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Any

from .server_http_utils import cors_origins as _cors_origins, json_dumps as _json_dumps
from .sessions.runs import _normalize_run_event
from .sessions.utils import redact_audit_text, sanitize_public_response


class FallbackHTTPHandler(BaseHTTPRequestHandler):
    """HTTP framing, public JSON, SSE and CORS for the fallback transport."""

    server_version = "AIASKAgent/0.1"

    def log_message(self, format: str, *args: Any) -> None:
        if os.getenv("AIASK_AGENT_HTTP_LOGS", "").strip() == "1":
            super().log_message(format, *args)

    def _send_json(self, status: int, payload: Any) -> None:
        body = _json_dumps(sanitize_public_response(payload, max_depth=10, max_items=500, max_text=4000))
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_sse(self, events: list[dict[str, Any]]) -> None:
        chunks: list[bytes] = []
        for raw_event in events:
            event = _normalize_run_event(raw_event)
            if event.get("id") is not None:
                chunks.append(f"id: {event['id']}\n".encode("utf-8"))
            if event.get("event"):
                chunks.append(f"event: {event['event']}\n".encode("utf-8"))
            chunks.append(b"data: ")
            chunks.append(_json_dumps(event))
            chunks.append(b"\n\n")
        self._send_sse_chunks(chunks)

    def _send_sse_chunks(self, chunks: list[bytes]) -> None:
        body = b"".join(chunks)
        self.send_response(200)
        self._send_cors_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()
        self.close_connection = True

    def _send_chat_completion_sse(self, result: Any, *, model: str) -> None:
        created = int(time.time())
        events = [
            {
                "data": {
                    "id": result.response_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
                }
            },
            {
                "data": {
                    "id": result.response_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": result.content}, "finish_reason": None}],
                    "aiask": {"session_id": result.session_id, "run_id": result.run_id},
                }
            },
            {
                "data": {
                    "id": result.response_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
            },
            {"data": "[DONE]"},
        ]
        chunks: list[bytes] = []
        for event in events:
            chunks.append(b"data: ")
            data = event["data"]
            chunks.append(b"[DONE]" if data == "[DONE]" else _json_dumps(data))
            chunks.append(b"\n\n")
        self._send_sse_chunks(chunks)

    def _send_response_sse(self, result: Any, *, model: str) -> None:
        events = [
            {
                "event": "response.created",
                "data": {"id": result.response_id, "status": "in_progress", "model": model},
            },
            {
                "event": "response.output_text.delta",
                "data": {"id": result.response_id, "delta": result.content},
            },
            {
                "event": "response.completed",
                "data": {"id": result.response_id, "status": result.status, "run_id": result.run_id},
            },
            {"data": "[DONE]"},
        ]
        chunks: list[bytes] = []
        for event in events:
            if event.get("event"):
                chunks.append(f"event: {event['event']}\n".encode("utf-8"))
            chunks.append(b"data: ")
            data = event["data"]
            chunks.append(b"[DONE]" if data == "[DONE]" else _json_dumps(data))
            chunks.append(b"\n\n")
        self._send_sse_chunks(chunks)

    def _send_cors_headers(self) -> None:
        origin = str(self.headers.get("Origin") or "").strip().rstrip("/")
        if origin and origin in _cors_origins():
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                ", ".join(
                    [
                        "Authorization",
                        "Content-Type",
                        "X-AIASK-Agent-Token",
                        "X-AIASK-Agent-Control-Token",
                        "X-AIASK-Local-Control-Token",
                        "X-AIASK-Session-Id",
                        "X-AIASK-User-Id",
                        "X-AIASK-Run-Id",
                        "X-AIASK-Trace-Id",
                    ]
                ),
            )

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_error_json(self, status: int, message: str, *, code: str | None = None) -> None:
        payload = {
            "error": {"message": redact_audit_text(message), "type": code or HTTPStatus(status).phrase},
            "secrets_redacted": True,
        }
        self._send_json(status, payload)
