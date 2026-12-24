"""Canonical market-code and flag parsing for research operations."""
import os
import re

from ..alternatives import _as_code_list

_MARKET_CODE_PATTERN = re.compile(r"^\d{6}$")


def _coerce_bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _env_bool(name: str, default: bool) -> bool:
    return _coerce_bool(os.getenv(name), default)


def _filter_market_codes(values) -> list[str]:
    items = []
    seen: set[str] = set()
    for code in _as_code_list(values):
        token = str(code or "").strip().split(".", 1)[0].strip()
        if not token or token in seen or not _MARKET_CODE_PATTERN.fullmatch(token):
            continue
        seen.add(token)
        items.append(token)
    return items
