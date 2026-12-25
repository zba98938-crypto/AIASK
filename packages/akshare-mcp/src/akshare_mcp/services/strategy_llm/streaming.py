"""Strategy HTTP transport, JSON and SSE responses, repair and format negotiation."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

import httpx

from ..llm_protocol import LLMProtocol
from .errors import StrategyLLMProviderCompatibilityError, StrategyLLMResponseParseError

logger = logging.getLogger(__name__)


class StrategyTransport(LLMProtocol):
    @staticmethod
    def _runtime_client_is_customized(client: Any) -> bool:
        if client is None:
            return False
        if not isinstance(client, httpx.AsyncClient):
            return True
        client_dict = getattr(client, "__dict__", {}) or {}
        return "post" in client_dict or "stream" in client_dict

    async def _ensure_runtime_async_state(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as _swallowed:
            logger.warning("strategy LLM transport: %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return
        loop_id = id(loop)
        if getattr(self, "_runtime_loop_id", None) == loop_id:
            return
        client = getattr(self, "_client", None)
        client_is_customized = self._runtime_client_is_customized(client)
        if client is not None and not client_is_customized:
            try:
                await client.aclose()
            except Exception as _swallowed:
                logger.warning("strategy LLM transport: %s and continued: %s", type(_swallowed).__name__, _swallowed)
                pass
        self._request_semaphore = asyncio.Semaphore(max(1, int(self.config.max_concurrency or 1)))
        if client is None or not client_is_customized:
            self._client = httpx.AsyncClient(follow_redirects=True, http2=False)
        self._runtime_loop_id = loop_id

    def _endpoint(self) -> str:
        base = self.config.base_url.rstrip("/")
        lowered = base.lower()
        if lowered.endswith("/chat/completions"):
            return base
        if lowered.endswith("/responses"):
            return base
        if lowered.endswith("/messages"):
            return base
        api_base = self._openai_compatible_api_base(base)
        provider = str(getattr(self.config, "provider", "") or "").strip().lower()
        if provider == "openai_responses":
            return f"{api_base}/responses"
        if provider in {"anthropic_messages", "anthropic"}:
            return f"{api_base}/messages"
        return f"{api_base}/chat/completions"

    def _adapt_payload_for_endpoint(self, payload: dict) -> dict:
        """Transform chat-completions payloads for provider-specific APIs."""
        provider = str(getattr(self.config, "provider", "") or "").strip().lower()
        if provider in {"anthropic_messages", "anthropic"}:
            messages = payload.get("messages") or []
            system_parts: list[str] = []
            adapted_messages: list[dict[str, Any]] = []
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "user").strip().lower()
                content = msg.get("content", "")
                if role == "system":
                    if content not in (None, ""):
                        system_parts.append(str(content))
                    continue
                if role not in {"user", "assistant"}:
                    role = "user"
                adapted_messages.append({"role": role, "content": content if content is not None else ""})
            if not adapted_messages:
                adapted_messages.append({"role": "user", "content": ""})
            raw_max_tokens = payload.get("max_tokens") or payload.get("max_output_tokens") or self.config.max_tokens or 1024
            try:
                max_tokens = max(1, int(raw_max_tokens))
            except Exception:
                max_tokens = 1024
            adapted = {
                "model": payload.get("model", self.config.model),
                "messages": adapted_messages,
                "max_tokens": max_tokens,
            }
            if system_parts:
                adapted["system"] = "\n\n".join(system_parts)
            if payload.get("temperature") is not None:
                adapted["temperature"] = payload["temperature"]
            return adapted
        if provider != "openai_responses":
            return payload
        # Convert chat completions format → Responses API format
        messages = payload.get("messages") or []
        # Build input from messages
        input_parts = []
        instructions = None
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                instructions = content
            else:
                input_parts.append({"role": role, "content": content})
        # Use last user message as input if simple
        if len(input_parts) == 1 and input_parts[0]["role"] == "user":
            input_value = input_parts[0]["content"]
        else:
            input_value = input_parts
        adapted = {
            "model": payload.get("model", self.config.model),
            "input": input_value,
            "store": False,
        }
        if instructions:
            adapted["instructions"] = instructions
        if payload.get("max_tokens"):
            adapted["max_output_tokens"] = payload["max_tokens"]
        if payload.get("temperature") is not None:
            adapted["temperature"] = payload["temperature"]
        return adapted

    @staticmethod
    def _extract_json_text(text: str) -> str:
        raw = str(text or "").strip()
        if not raw:
            return raw

        def balanced_slice(value: str, start: int) -> str:
            if start < 0 or start >= len(value) or value[start] not in "{[":
                return ""
            stack: list[str] = []
            in_string = False
            escaped = False
            pairs = {"{": "}", "[": "]"}
            for index in range(start, len(value)):
                char = value[index]
                if in_string:
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        in_string = False
                    continue
                if char == '"':
                    in_string = True
                    continue
                if char in pairs:
                    stack.append(pairs[char])
                    continue
                if char in "}]":
                    if not stack or char != stack[-1]:
                        return ""
                    stack.pop()
                    if not stack:
                        return value[start : index + 1].strip()
            return ""

        def first_balanced_json(value: str) -> str:
            for index, char in enumerate(value):
                if char in "{[":
                    candidate = balanced_slice(value, index)
                    if candidate:
                        return candidate
            return ""

        fence_blocks = re.findall(r"```[^\n`]*\n?(.*?)```", raw, flags=re.S)
        for block in fence_blocks:
            candidate = first_balanced_json(str(block or "").strip())
            if candidate:
                return candidate
        if raw.startswith("{") or raw.startswith("["):
            candidate = balanced_slice(raw, 0)
            if candidate:
                return candidate
            return raw
        candidate = first_balanced_json(raw)
        if candidate:
            return candidate
        return raw

    @staticmethod
    def _extract_content(payload: dict[str, Any]) -> str:
        anthropic_content = payload.get("content")
        if isinstance(anthropic_content, list):
            parts = []
            for item in anthropic_content:
                if isinstance(item, dict):
                    text = item.get("text")
                    if text:
                        parts.append(str(text))
                elif item not in (None, ""):
                    parts.append(str(item))
            if parts:
                return "\n".join(parts)
        if isinstance(anthropic_content, str) and anthropic_content:
            return anthropic_content
        choices = list(payload.get("choices") or [])
        if choices:
            first_choice = dict(choices[0] or {})
            message = dict(first_choice.get("message") or {})
            content = message.get("content")
            if isinstance(content, list):
                return "\n".join(str(item.get("text") or item) for item in content)
            if content not in (None, ""):
                return str(content)
            message_text = message.get("text")
            if message_text not in (None, ""):
                return str(message_text)
            choice_text = first_choice.get("text")
            if choice_text not in (None, ""):
                return str(choice_text)
            delta = dict(first_choice.get("delta") or {})
            delta_content = delta.get("content")
            if isinstance(delta_content, list):
                return "\n".join(str(item.get("text") or item) for item in delta_content)
            if delta_content not in (None, ""):
                return str(delta_content)
            # Fallback: DeepSeek-V4-pro / R1 style returns reasoning_content when content is empty
            # (2026-05-28: official DeepSeek API returns msg.reasoning_content for v4-pro)
            reasoning_content = message.get("reasoning_content")
            if isinstance(reasoning_content, list):
                return "\n".join(str(item.get("text") or item) for item in reasoning_content)
            if reasoning_content not in (None, ""):
                return str(reasoning_content)
        output = list(payload.get("output") or [])
        parts = []
        for item in output:
            for content in list((item or {}).get("content") or []):
                text = content.get("text") if isinstance(content, dict) else None
                if text:
                    parts.append(str(text))
        if parts:
            return "\n".join(parts)
        output_text = payload.get("output_text")
        if output_text not in (None, ""):
            return str(output_text)
        return ""

    def _raise_response_parse_error(
        self,
        message: str,
        *,
        response: Optional[httpx.Response],
        payload: Any = None,
        raw_text_preview: str = "",
        content_preview: str = "",
    ) -> None:
        metrics = self._response_structure_metrics(payload, response=response)
        if raw_text_preview:
            metrics["raw_text_preview"] = str(raw_text_preview)[:400]
        if content_preview:
            metrics["content_preview"] = str(content_preview)[:400]
        raise StrategyLLMResponseParseError(
            json.dumps(
                {
                    "error": str(message),
                    "status_code": getattr(response, "status_code", None),
                    **metrics,
                },
                ensure_ascii=False,
                default=str,
            )
        )

    def _response_structure_metrics(
        self,
        payload: Any,
        *,
        response: Optional[httpx.Response],
    ) -> dict[str, Any]:
        body = dict(payload or {}) if isinstance(payload, dict) else {}
        choices = list(body.get("choices") or [])
        first_choice = dict(choices[0] or {}) if choices else {}
        message = dict(first_choice.get("message") or {})
        usage = dict(body.get("usage") or {})
        try:
            raw_preview = json.dumps(body, ensure_ascii=False, default=str)[:400]
        except Exception:
            raw_preview = str(body)[:400]
        return {
            "response_content_type": str((getattr(response, "headers", {}) or {}).get("content-type") or ""),
            "response_keys": sorted(str(key) for key in list(body.keys())[:20]),
            "choice_keys": sorted(str(key) for key in list(first_choice.keys())[:20]),
            "message_keys": sorted(str(key) for key in list(message.keys())[:20]),
            "finish_reason": first_choice.get("finish_reason"),
            "completion_tokens": usage.get("completion_tokens"),
            "raw_response_preview": raw_preview,
        }

    @staticmethod
    def _has_direct_json_payload(payload: Any) -> bool:
        if isinstance(payload, list):
            return True
        if not isinstance(payload, dict):
            return False
        return "choices" not in payload and "output" not in payload and "content" not in payload

    def _should_retry_without_response_format(
        self,
        exc: StrategyLLMProviderCompatibilityError,
        *,
        request_payload: Optional[dict[str, Any]],
    ) -> bool:
        if not isinstance(request_payload, dict):
            return False
        if "response_format" not in request_payload:
            return False
        metrics = dict(getattr(exc, "metrics", {}) or {})
        content_type = str(metrics.get("response_content_type") or "").strip().lower()
        if "application/json" not in content_type:
            return False
        return self._is_empty_200_compatibility_metrics(
            {
                **metrics,
                "last_error": metrics.get("last_error") or self._error_text(exc),
            }
        )

    async def _stream_parse_response_payload(
        self,
        *,
        headers: dict[str, Any],
        request_payload: dict[str, Any],
        request_kind: str,
        timeout: httpx.Timeout,
    ) -> tuple[Any, Any, str]:
        await self._ensure_runtime_async_state()
        stream_method = getattr(self._client, "stream", None)
        if not callable(stream_method):
            self._raise_compatibility_error(
                f"{request_kind}: stream fallback unavailable for event-stream compatibility replay",
                response=None,
                payload=None,
                empty_200_response=True,
                extra_metrics={
                    "response_content_type": "text/event-stream",
                    "stream_fallback_unavailable": True,
                },
            )

        stream_payload = dict(request_payload or {})
        stream_payload["stream"] = True
        raw_chunks: list[str] = []
        async with self._client.stream(
            "POST",
            self._endpoint(),
            headers={**headers, "Accept": "text/event-stream, application/json"},
            json=stream_payload,
            timeout=timeout,
        ) as response:
            response.raise_for_status()
            async for chunk in response.aiter_text():
                if chunk:
                    raw_chunks.append(str(chunk))
        raw_text = "".join(raw_chunks)
        events = self._parse_sse_events(raw_text)
        content_parts: list[str] = []
        last_payload: dict[str, Any] = {}
        for event in events:
            payload = event.get("payload")
            if isinstance(payload, dict):
                last_payload = payload
                text = self._extract_stream_event_text(payload, event_name=str(event.get("event") or ""))
                if text:
                    content_parts.append(text)
        content = "".join(content_parts)
        if not str(content or "").strip():
            self._raise_missing_content_error(
                request_kind=f"{request_kind}: stream replay",
                payload=last_payload or None,
                response=response,
            )
        parsed_text = self._extract_json_text(content)
        if not str(parsed_text or "").strip():
            self._raise_compatibility_error(
                f"{request_kind}: stream replay content missing JSON payload",
                response=response,
                payload=last_payload or None,
                raw_text_preview=raw_text,
                content_preview=content,
            )
        try:
            parsed = json.loads(parsed_text)
        except Exception as exc:
            self._raise_response_parse_error(
                f"{request_kind}: stream replay content is not valid JSON ({self._error_text(exc)})",
                response=response,
                payload=last_payload or None,
                raw_text_preview=raw_text,
                content_preview=content,
            )

        synthetic_body = {
            "id": last_payload.get("id") if isinstance(last_payload, dict) else None,
            "object": last_payload.get("object") if isinstance(last_payload, dict) else None,
            "model": last_payload.get("model") if isinstance(last_payload, dict) else None,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": content,
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": last_payload.get("usage") if isinstance(last_payload, dict) else None,
            "compatibility_mode": "chat_stream_replay",
        }
        return parsed, synthetic_body, content

    def _parse_response_payload(
        self,
        response: httpx.Response,
        *,
        request_kind: str,
    ) -> tuple[Any, Any, str]:
        try:
            raw_text = str(getattr(response, "text", "") or "")
        except Exception:
            raw_text = ""
        try:
            body = response.json()
        except Exception as exc:
            empty_200_response = int(getattr(response, "status_code", 0) or 0) == 200 and not raw_text.strip()
            self._raise_compatibility_error(
                f"{request_kind}: response body is not valid JSON ({self._error_text(exc)})",
                response=response,
                payload={},
                raw_text_preview=raw_text,
                empty_200_response=empty_200_response,
            )
        if self._has_direct_json_payload(body):
            return body, body, ""
        content = self._extract_content(body if isinstance(body, dict) else {})
        if not str(content or "").strip():
            self._raise_missing_content_error(
                request_kind=request_kind,
                payload=body,
                response=response,
            )
        parsed_text = self._extract_json_text(content)
        if not str(parsed_text or "").strip():
            self._raise_response_parse_error(
                f"{request_kind}: response content missing JSON payload",
                response=response,
                payload=body,
                raw_text_preview=raw_text,
                content_preview=content,
            )
        try:
            parsed = json.loads(parsed_text)
        except Exception as exc:
            self._raise_response_parse_error(
                f"{request_kind}: response content is not valid JSON ({self._error_text(exc)})",
                response=response,
                payload=body,
                raw_text_preview=raw_text,
                content_preview=content,
            )
        return parsed, body, content

    @staticmethod
    def _truncate_json_repair_text(value: Any, limit: int = 12000) -> str:
        text = str(value or "").strip()
        if len(text) <= limit:
            return text
        return text[: max(0, int(limit or 0) - 20)] + "\n...[truncated]"

    @staticmethod
    def _repair_response_format_for_payload(request_payload: dict[str, Any]) -> dict[str, Any]:
        response_format = dict((request_payload or {}).get("response_format") or {})
        if response_format.get("type") == "json_schema":
            return response_format
        return {"type": "json_object"}

    async def _repair_non_json_response_payload(
        self,
        *,
        headers: dict[str, Any],
        request_payload: dict[str, Any],
        request_kind: str,
        timeout: httpx.Timeout,
        source_content: str,
        source_error: Exception,
    ) -> tuple[Any, Any, str]:
        messages = list((request_payload or {}).get("messages") or [])
        original_system = ""
        original_user = ""
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "").strip().lower()
            content = str(message.get("content") or "")
            if role == "system" and not original_system:
                original_system = content
            elif role == "user":
                original_user = content

        repair_payload = {
            "model": (request_payload or {}).get("model", self.config.model),
            "temperature": 0,
            "max_tokens": max(128, int((request_payload or {}).get("max_tokens") or 512)),
            "response_format": self._repair_response_format_for_payload(request_payload),
            "stream": False,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a strict JSON repair layer for an automated trading strategy pipeline. "
                        "Return exactly one valid JSON object or array. Do not use markdown. "
                        "Do not add explanations. Preserve the prior answer's intent and schema. "
                        "If the prior answer has no usable signal for a required list, return an empty list for that key."
                    ),
                },
                {
                    "role": "user",
                    "content": "\n".join(
                        [
                            f"Request kind: {request_kind}",
                            "Original system instructions:",
                            self._truncate_json_repair_text(original_system, 3000),
                            "Original user instructions:",
                            self._truncate_json_repair_text(original_user, 9000),
                            "Previous assistant response that was not valid JSON:",
                            self._truncate_json_repair_text(source_content, 12000),
                            "Return only the repaired JSON now.",
                        ]
                    ),
                },
            ],
        }
        actual_payload = self._adapt_payload_for_endpoint(repair_payload)
        repair_response = await self._client.post(
            self._endpoint(),
            headers=headers,
            json=actual_payload,
            timeout=timeout,
        )
        repair_response.raise_for_status()
        parsed, repair_body, repair_content = self._parse_response_payload(
            repair_response,
            request_kind=f"{request_kind}: json-repair replay",
        )
        synthetic_body = dict(repair_body or {}) if isinstance(repair_body, dict) else {"raw_response": repair_body}
        synthetic_body["compatibility_mode"] = "chat_json_repair_replay"
        synthetic_body["json_repair"] = {
            "source_content_chars": len(str(source_content or "")),
            "source_error_type": source_error.__class__.__name__,
            "source_error_preview": self._error_text(source_error)[:240],
        }
        return parsed, synthetic_body, repair_content

    async def _request_and_parse_payload(
        self,
        *,
        headers: dict[str, Any],
        request_payload: dict[str, Any],
        request_kind: str,
        timeout: httpx.Timeout,
        allow_response_format_replay: bool = True,
        allow_json_repair_replay: bool = True,
    ) -> tuple[Any, Any, str, str]:
        await self._ensure_runtime_async_state()
        # Transform payload for Responses API if needed
        actual_payload = self._adapt_payload_for_endpoint(request_payload)
        response = await self._client.post(
            self._endpoint(),
            headers=headers,
            json=actual_payload,
            timeout=timeout,
        )
        response.raise_for_status()
        try:
            parsed, body, content = self._parse_response_payload(
                response,
                request_kind=request_kind,
            )
            return parsed, body, content, "direct"
        except StrategyLLMResponseParseError as exc:
            if allow_json_repair_replay:
                try:
                    response_body = response.json()
                    source_content = self._extract_content(
                        response_body if isinstance(response_body, dict) else {}
                    )
                except Exception:
                    source_content = ""
                if str(source_content or "").strip():
                    parsed, body, content = await self._repair_non_json_response_payload(
                        headers=headers,
                        request_payload=request_payload,
                        request_kind=request_kind,
                        timeout=timeout,
                        source_content=source_content,
                        source_error=exc,
                    )
                    return parsed, body, content, "chat_json_repair_replay"
            raise
        except StrategyLLMProviderCompatibilityError as exc:
            if self._should_retry_with_stream(exc):
                try:
                    parsed, body, content = await self._stream_parse_response_payload(
                        headers=headers,
                        request_payload=request_payload,
                        request_kind=request_kind,
                        timeout=timeout,
                    )
                    return parsed, body, content, "chat_stream_replay"
                except StrategyLLMProviderCompatibilityError as _swallowed:
                    logger.warning("strategy LLM transport: %s and continued: %s", type(_swallowed).__name__, _swallowed)
                    pass
            if allow_response_format_replay and self._should_retry_without_response_format(
                exc,
                request_payload=request_payload,
            ):
                replay_payload = dict(request_payload or {})
                replay_payload.pop("response_format", None)
                parsed, body, content, inner_mode = await self._request_and_parse_payload(
                    headers=headers,
                    request_payload=replay_payload,
                    request_kind=f"{request_kind}: no-response-format replay",
                    timeout=timeout,
                    allow_response_format_replay=False,
                    allow_json_repair_replay=allow_json_repair_replay,
                )
                replay_mode = (
                    "chat_no_response_format_replay"
                    if inner_mode == "direct"
                    else f"chat_no_response_format_{inner_mode}"
                )
                if isinstance(body, dict):
                    body = {
                        **body,
                        "compatibility_mode": replay_mode,
                    }
                return parsed, body, content, replay_mode
            raise

    def _raise_compatibility_error(
        self,
        message: str,
        *,
        response: Optional[httpx.Response],
        payload: Any = None,
        raw_text_preview: str = "",
        content_preview: str = "",
        empty_200_response: bool = False,
        extra_metrics: Optional[dict[str, Any]] = None,
    ) -> None:
        metrics = self._response_structure_metrics(payload, response=response)
        if raw_text_preview:
            metrics["raw_text_preview"] = str(raw_text_preview)[:400]
        if content_preview:
            metrics["content_preview"] = str(content_preview)[:400]
        if extra_metrics:
            metrics.update(dict(extra_metrics or {}))
        raise StrategyLLMProviderCompatibilityError(
            message,
            metrics={
                "status": "compatibility_failed",
                "last_error_type": "ProviderCompatibilityError",
                "last_error_status_code": getattr(response, "status_code", None),
                "empty_200_response": bool(empty_200_response),
                **metrics,
            },
        )

    def _raise_missing_content_error(
        self,
        *,
        request_kind: str,
        payload: Any,
        response: Optional[httpx.Response],
    ) -> None:
        metrics = self._response_structure_metrics(payload, response=response)
        content_type = str(metrics.get("response_content_type") or "unknown")
        choice_keys = metrics.get("choice_keys") or []
        message_keys = metrics.get("message_keys") or []
        self._raise_compatibility_error(
            f"{request_kind}: response missing extractable content "
            f"(content-type={content_type}, choice_keys={choice_keys}, message_keys={message_keys})",
            response=response,
            payload=payload,
            empty_200_response=True,
        )
