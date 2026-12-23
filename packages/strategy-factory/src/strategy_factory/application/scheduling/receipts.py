"""Interpret acknowledgements without confusing a stored outcome with a write error."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_FLAGS = ("success", "ok", "accepted", "persisted", "acknowledged")
_POSITIVE = {"ok", "success", "accepted", "saved", "persisted", "acknowledged"}


def has_negative_flag(record: Mapping[str, Any]) -> bool:
    """A non-affirmative provider flag invalidates a record even if its ID matches."""
    return any(record[key] is not True for key in _FLAGS if key in record)


def require_write(
    operation: str,
    receipt: Any,
    *,
    identity: Mapping[str, Any],
    status: str | None = None,
    error: Any = None,
    allow_void: bool = False,
) -> dict[str, Any]:
    """Return a matching stored record, or an empty mapping for an explicit acknowledgement."""
    if receipt is True or (allow_void and receipt is None):
        return {}
    detail = receipt
    if isinstance(receipt, Mapping):
        for key, expected in identity.items():
            if key in receipt and receipt[key] != expected:
                raise RuntimeError(f"{operation} returned a different {key}")
        flags = any(key in receipt for key in _FLAGS)
        actual = str(receipt.get("status") or "").strip().lower()
        matches = bool(identity) and all(key in receipt for key in identity)
        outcome = actual == str(status or "").strip().lower()
        if not has_negative_flag(receipt):
            # A persisted failure may itself have an error. Only the original
            # record can acknowledge that write without a positive flag.
            if matches and outcome and (not receipt.get("error") or receipt["error"] == error):
                return dict(receipt)
            if not receipt.get("error") and (not actual or actual in _POSITIVE):
                if (flags or actual) and not (status and matches and actual and not outcome):
                    return {}
        detail = receipt.get("error") or receipt.get("reason") or receipt.get("message") or actual or "invalid receipt"
    raise RuntimeError(f"{operation} rejected: {detail!s}")
