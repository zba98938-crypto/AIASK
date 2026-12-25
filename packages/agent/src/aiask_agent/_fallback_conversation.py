"""Legacy conversation request normalization, execution and stream selection."""

from __future__ import annotations

import asyncio
from typing import Any

from ._fallback_request import FallbackRequestHandler
from .models.responses import chat_completion_payload, messages_from_responses_payload, responses_payload
from .route_auth import mode_error_status


def serve_conversation(handler: FallbackRequestHandler, payload: dict[str, Any], *, chat: bool) -> None:
    if not handler._api_authorized():
        handler._send_error_json(401, "unauthorized", code="unauthorized")
        return
    if chat:
        messages = payload.get("messages")
        if not isinstance(messages, list):
            handler._send_error_json(400, "messages must be an array", code="invalid_request")
            return
    else:
        messages = messages_from_responses_payload(payload)
    runtime, mode, auth = handler._mode_runtime(payload)
    if not auth[0] or runtime is None:
        handler._send_error_json(mode_error_status(auth[1]), auth[1] or "unauthorized", code="mode_unauthorized")
        return
    model = str(payload.get("model") or runtime.model)
    try:
        result = asyncio.run(
            runtime.run(
                [dict(item) for item in messages if isinstance(item, dict)] if chat else messages,
                session_id=payload.get("session_id") or handler.headers.get("X-AIASK-Session-Id"),
                user_id=payload.get("user_id") or handler.headers.get("X-AIASK-User-Id"),
                stream=bool(payload.get("stream", False)),
            )
        )
    except Exception as exc:
        handler._send_error_json(500, str(exc), code="agent_error")
        return
    if bool(payload.get("stream", False)):
        send_stream = handler._send_chat_completion_sse if chat else handler._send_response_sse
        send_stream(result, model=model)
        return
    response = chat_completion_payload(result, model=model) if chat else responses_payload(result, model=model)
    response["aiask" if chat else "metadata"]["mode"] = mode
    handler._send_json(200, response)
