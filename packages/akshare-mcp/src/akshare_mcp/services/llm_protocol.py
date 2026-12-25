"""Stateless gateway protocol shared by the strategy and factor providers."""
from __future__ import annotations

import json
from typing import Any, Optional


class LLMProtocol:
    @staticmethod
    def _openai_compatible_api_base(base_url: str) -> str:
        base = str(base_url or "").rstrip("/")
        if not base:
            return base
        lowered = base.lower()
        if lowered.endswith(("/chat/completions", "/responses", "/messages")):
            return base
        remainder = base.split("://", 1)[1] if "://" in base else base
        path = remainder.split("/", 1)[1] if "/" in remainder else ""
        if not path:
            return f"{base}/v1"
        return base

    @staticmethod
    def _error_text(exc: Exception) -> str:
        text = str(exc or "").strip()
        return text or exc.__class__.__name__

    @classmethod
    def _append_text_fragments(cls, fragments: list[str], value: Any) -> None:
        if value is None:
            return
        if isinstance(value, str):
            fragments.append(value)
            return
        if isinstance(value, list):
            for item in value:
                cls._append_text_fragments(fragments, item)
            return
        if isinstance(value, dict):
            if isinstance(value.get("text"), str):
                fragments.append(str(value.get("text") or ""))
            elif "text" in value:
                cls._append_text_fragments(fragments, value.get("text"))
            if isinstance(value.get("delta"), str):
                fragments.append(str(value.get("delta") or ""))
            elif "delta" in value:
                cls._append_text_fragments(fragments, value.get("delta"))
            if "content" in value:
                cls._append_text_fragments(fragments, value.get("content"))
            if "output_text" in value:
                cls._append_text_fragments(fragments, value.get("output_text"))
            # DeepSeek-V4-pro / R1 style: also collect reasoning_content from deltas/messages
            # (2026-05-28: official DeepSeek API returns reasoning_content for v4-pro)
            if "reasoning_content" in value:
                cls._append_text_fragments(fragments, value.get("reasoning_content"))

    @classmethod
    def _extract_stream_event_text(cls, payload: Any, *, event_name: str = "") -> str:
        fragments: list[str] = []
        if not isinstance(payload, dict):
            return ""

        for choice in list(payload.get("choices") or []):
            if not isinstance(choice, dict):
                continue
            cls._append_text_fragments(fragments, choice.get("delta"))
            cls._append_text_fragments(fragments, choice.get("message"))

        payload_type = str(payload.get("type") or event_name or "").strip().lower()
        if payload_type.endswith("output_text.delta"):
            cls._append_text_fragments(fragments, payload.get("delta"))
        if payload_type.endswith("output_text.done"):
            cls._append_text_fragments(fragments, payload.get("text"))

        cls._append_text_fragments(fragments, payload.get("item"))
        cls._append_text_fragments(fragments, payload.get("response"))
        return "".join(fragments)

    @staticmethod
    def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        current_event: Optional[str] = None
        current_data_lines: list[str] = []

        def _flush() -> None:
            nonlocal current_event, current_data_lines
            if current_event is None and not current_data_lines:
                return
            data_raw = "\n".join(current_data_lines).strip()
            record: dict[str, Any] = {
                "event": current_event,
                "data_raw": data_raw,
            }
            if data_raw == "[DONE]":
                record["done"] = True
            elif data_raw:
                try:
                    record["payload"] = json.loads(data_raw)
                except Exception:
                    record["payload"] = None
            events.append(record)
            current_event = None
            current_data_lines = []

        for raw_line in str(raw_text or "").splitlines():
            line = raw_line.rstrip("\r")
            if not line.strip():
                _flush()
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                current_event = line[len("event:") :].strip() or None
                continue
            if line.startswith("data:"):
                current_data_lines.append(line[len("data:") :].strip())
                continue
        _flush()
        return events

    def _should_retry_with_stream(self, exc: ValueError) -> bool:
        metrics = dict(getattr(exc, "metrics", {}) or {})
        content_type = str(metrics.get("response_content_type") or "").strip().lower()
        error_text = self._error_text(exc).lower()
        if "missing extractable content" in error_text:
            return True
        return "text/event-stream" in content_type
