"""Action failures, public result redaction, and private execution context."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...sessions.utils import redact_audit_text, sanitize_public_response


def _dependency_missing(exc: BaseException, *, dependency: str) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "configured": False,
            "dependency": dependency,
            "detail": str(exc),
        },
        "error": str(exc),
        "error_code": f"MISSING_{dependency.upper()}",
    }


def _execution_failed(exc: BaseException, *, action: str, dependency: str) -> dict[str, Any]:
    return {
        "success": False,
        "data": {
            "configured": False,
            "dependency": dependency,
            "action": action,
            "detail": str(exc),
        },
        "error": str(exc),
        "error_code": f"{dependency.upper()}_EXECUTION_FAILED",
    }


def _public_desktop_result(result: Any) -> dict[str, Any]:
    """Return an HTTP/model-safe Desktop payload."""

    safe = sanitize_public_response(result, max_depth=10, max_items=300, max_text=4000)
    if isinstance(safe, dict):
        if safe.get("error") is not None:
            safe["error"] = redact_audit_text(safe.get("error"))
        safe["secrets_redacted"] = True
        return safe
    return {
        "success": True,
        "data": safe,
        "error": None,
        "secrets_redacted": True,
    }


def _state_path_from_payload(payload: dict[str, Any]) -> Path | None:
    raw = str(payload.pop("_state_path", "") or "").strip()
    return Path(raw) if raw else None
