from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

from ..json_utils import dumps_json
from ..tool_risk import metadata_is_read_only

DEFAULT_SYSTEM_PROMPT = (
    "You are AIASK Agent, a financial research and strategy review runtime. "
    "Use only the tools currently provided by the AIASK Agent runtime and follow the active toolset policy. "
    "Never request live trading or direct manager access."
)


class _RuntimeToolCallingMixin:
    @staticmethod
    def _openai_tool_name(tool: dict[str, Any]) -> str:
        return str(dict(tool.get("function") or {}).get("name") or "")

    @classmethod
    def _openai_tool_names(cls, tools: list[dict[str, Any]]) -> list[str]:
        return [name for name in (cls._openai_tool_name(tool) for tool in list(tools or [])) if name]

    def _build_context(self, session_id: str, *, extra_system_messages: list[dict[str, Any] | None] | None = None) -> list[dict[str, Any]]:
        history = self.session_store.get_messages(session_id)
        extras = [dict(item) for item in list(extra_system_messages or []) if isinstance(item, dict)]
        if history and history[0].get("role") == "system":
            return [*list(history), *extras]
        return [{"role": "system", "content": DEFAULT_SYSTEM_PROMPT}, *extras, *history]

    @staticmethod
    def _normalize_message(message: dict[str, Any]) -> dict[str, Any]:
        payload = dict(message or {})
        role = str(payload.get("role") or "user").strip() or "user"
        payload["role"] = role
        payload.setdefault("content", "")
        return payload

    def _explicit_tool_call_from_context(self, messages: list[dict[str, Any]]) -> dict[str, Any] | None:
        text = self._latest_user_text(messages)
        if not text:
            return None
        match = re.search(r"tool:\s*(agent_[A-Za-z0-9_]+)", text)
        explicit_tool_syntax = True
        if not match:
            match = re.search(
                r"(?:调用|执行|运行|使用|call|use|run)\s*(?:工具|tool)?\s*[:：]?\s*(agent_[A-Za-z0-9_]+)",
                text,
                flags=re.IGNORECASE,
            )
            explicit_tool_syntax = False
        if not match:
            return None
        tool_name = match.group(1)
        tool = self.tool_registry.get(tool_name)
        if tool is None:
            return None
        metadata = dict(getattr(tool, "metadata", {}) or {})
        if not explicit_tool_syntax and not metadata_is_read_only(metadata, target=tool_name):
            return None
        arguments = self._json_object_after(text, match.end())
        return {
            "id": f"call_{uuid4().hex[:12]}",
            "type": "function",
            "function": {
                "name": tool_name,
                "arguments": dumps_json(arguments, ensure_ascii=False, sort_keys=True),
            },
        }

    @staticmethod
    def _latest_user_text(messages: list[dict[str, Any]]) -> str:
        for message in reversed(messages or []):
            if message.get("role") == "user":
                return str(message.get("content") or "")
        return ""

    @staticmethod
    def _json_object_after(text: str, start: int) -> dict[str, Any]:
        tail = str(text or "")[start:].lstrip()
        if not tail.startswith("{"):
            return {}
        try:
            parsed, _ = json.JSONDecoder().raw_decode(tail)
        except Exception:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def _parse_tool_call(call: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
        function = dict(call.get("function") or {})
        name = str(function.get("name") or call.get("name") or "").strip()
        raw_arguments = function.get("arguments", call.get("arguments", {}))
        if isinstance(raw_arguments, dict):
            arguments = dict(raw_arguments)
            corrected = False
        else:
            try:
                parsed = json.loads(str(raw_arguments or "{}"))
                arguments = parsed if isinstance(parsed, dict) else {}
                corrected = False
            except Exception:
                arguments = {}
                corrected = True
        return name, arguments, corrected

    @staticmethod
    def _merge_usage(current: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
        merged = dict(current or {})
        for key, value in dict(update or {}).items():
            if isinstance(value, (int, float)):
                merged[key] = merged.get(key, 0) + value
            else:
                merged[key] = value
        return merged

    @staticmethod
    def _estimate_tokens(messages: list[dict[str, Any]]) -> int:
        return sum(max(1, len(str(message.get("content") or "")) // 4) + 8 for message in messages)

    @staticmethod
    def _message_role_counts(messages: list[dict[str, Any]]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for message in list(messages or []):
            role = str(message.get("role") or "message").strip() or "message"
            counts[role] = counts.get(role, 0) + 1
        return counts
