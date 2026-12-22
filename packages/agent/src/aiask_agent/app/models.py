from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..models.responses import (
    chat_completion_payload as _chat_completion_payload,
    messages_from_responses_payload as _messages_from_responses_payload,
    responses_payload as _responses_payload,
)
from ..models.settings import (
    ai_config_payload_for_runtime as _ai_config_payload_for_runtime,
    ai_models_payload_for_runtime as _ai_models_payload_for_runtime,
    ai_smoke_payload_for_runtime as _ai_smoke_payload_for_runtime,
    ai_status_payload_for_runtime as _ai_status_payload_for_runtime,
    save_ai_config_for_runtime as _save_ai_config_for_runtime,
)
from ..models.streaming import (
    chat_completion_sse_stream as _chat_completion_sse_stream,
    response_sse_stream as _response_sse_stream,
)
from ..runtime import AgentRuntime


@dataclass(frozen=True, slots=True)
class ModelResponse:
    runtime: AgentRuntime

    messages_from_responses_payload = staticmethod(_messages_from_responses_payload)
    responses_payload = staticmethod(_responses_payload)
    response_sse = staticmethod(_response_sse_stream)
    chat_completion_payload = staticmethod(_chat_completion_payload)
    chat_completion_sse = staticmethod(_chat_completion_sse_stream)

    def ai_status_payload(self) -> dict[str, Any]:
        return _ai_status_payload_for_runtime(self.runtime)

    async def ai_smoke_payload(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return await _ai_smoke_payload_for_runtime(self.runtime, payload)

    async def ai_models_payload(self) -> dict[str, Any]:
        return await _ai_models_payload_for_runtime(self.runtime)

    def ai_config_payload(self) -> dict[str, Any]:
        return _ai_config_payload_for_runtime(self.runtime)

    async def ai_config_save_payload(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return await _save_ai_config_for_runtime(self.runtime, payload)
