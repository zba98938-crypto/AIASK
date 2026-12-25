"""Public financial manager responses, including redaction of nested manager values."""

from __future__ import annotations

from typing import Any

from .financial_requests import RejectedRequest
from .sessions.utils import redact_audit_text


def _redact_secrets(value: Any) -> Any:
    if isinstance(value, str):
        return redact_audit_text(value)
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(token in lowered for token in ("secret", "token", "api_key", "apikey", "password", "credential")):
                redacted[str(key)] = "[REDACTED]"
            else:
                redacted[str(key)] = _redact_secrets(item)
        return redacted
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    return value


def financial_rejection(operation: str, failure: RejectedRequest) -> dict[str, Any]:
    data = failure.data
    if data is not None and "params" in data:
        data = {**data, "params": _redact_secrets(data["params"])}
    return {
        "object": f"aiask.financial_manager.{operation}",
        "success": False,
        "data": data,
        "error": failure.error,
        "error_code": failure.code,
        "secrets_redacted": True,
    }


def financial_result(
    action: dict[str, Any], result: dict[str, Any], *, query_tool: str | None = None,
) -> dict[str, Any]:
    operation = "query" if query_tool is not None else "intent"
    return {
        "object": f"aiask.financial_manager.{operation}",
        "capability_id": action.get("capability_id"),
        "action_id": action.get("action_id"),
        **({"tool": query_tool} if query_tool is not None else {}),
        "success": bool(result.get("success")),
        "data": _redact_secrets(result.get("data")),
        "error": _redact_secrets(result.get("error")),
        "error_code": result.get("error_code"),
        "meta": _redact_secrets(result.get("meta")),
        "secrets_redacted": True,
    }
