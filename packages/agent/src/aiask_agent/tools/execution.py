"""Invoke registered tools and normalize their model-visible envelopes."""

from __future__ import annotations

import inspect
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from ..sessions.utils import redact_audit_text, sanitize_public_response
from .policy import ToolPolicyEngine

ToolHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]] | dict[str, Any]]


def _sanitize_tool_public_payload(value: Any) -> Any:
    return sanitize_public_response(value, max_depth=12, max_items=500, max_text=4000)


def aiask_envelope(
    success: bool,
    *,
    data: Any,
    error: str | None,
    tool_name: str,
    source_chain: list[str] | None = None,
    side_effect: dict[str, Any] | None = None,
    error_code: str | None = None,
) -> dict[str, Any]:
    meta = {
        "trace_id": f"aiask-agent:{tool_name}:{int(time.time() * 1000)}:{uuid4().hex[:8]}",
        "source_chain": list(source_chain or ["aiask_agent"]),
        "side_effect": side_effect
        or {
            "level": "read_only",
            "target": tool_name,
            "confirmation_required": False,
            "idempotent": True,
        },
    }
    payload = {
        "success": bool(success),
        "data": _sanitize_tool_public_payload(data),
        "error": redact_audit_text(error) if error is not None else None,
        "meta": _sanitize_tool_public_payload(meta),
    }
    if error_code:
        payload["error_code"] = error_code
    return payload


def ensure_aiask_envelope(
    value: Any,
    *,
    tool_name: str,
    source_chain: list[str] | None = None,
) -> dict[str, Any]:
    if isinstance(value, dict) and {"success", "data", "error"}.issubset(value):
        result = dict(value)
        meta = dict(result.get("meta") or {})
        meta.setdefault(
            "trace_id",
            f"aiask-agent:{tool_name}:{int(time.time() * 1000)}:{uuid4().hex[:8]}",
        )
        chain = meta.get("source_chain") or source_chain or ["aiask_agent"]
        meta["source_chain"] = [str(item) for item in chain if str(item).strip()]
        side_effect = meta.get("side_effect")
        if not isinstance(side_effect, dict):
            side_effect = {
                "level": "read_only",
                "target": tool_name,
                "confirmation_required": False,
                "idempotent": True,
            }
        meta["side_effect"] = side_effect
        meta.setdefault("toolset", "finance_safe")
        result["data"] = _sanitize_tool_public_payload(result.get("data"))
        result["meta"] = _sanitize_tool_public_payload(meta)
        if result.get("error") is not None:
            result["error"] = redact_audit_text(result.get("error"))
        return result
    return aiask_envelope(
        True,
        data=value,
        error=None,
        tool_name=tool_name,
        source_chain=source_chain,
    )


async def execute_tool(
    handler: ToolHandler,
    name: str,
    arguments: dict[str, Any] | None,
    *,
    policy_engine: ToolPolicyEngine,
) -> dict[str, Any]:
    try:
        result = handler(dict(arguments or {}))
        if inspect.isawaitable(result):
            result = await result
        payload = ensure_aiask_envelope(
            result,
            tool_name=name,
            source_chain=["aiask_agent.tool_registry"],
        )
        payload["meta"]["toolset"] = policy_engine.toolset
        return payload
    except Exception as exc:
        return aiask_envelope(
            False,
            data=None,
            error=str(exc),
            tool_name=name,
            source_chain=["aiask_agent.tool_registry"],
            error_code="TOOL_EXECUTION_ERROR",
        )
