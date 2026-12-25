"""Build catalog views and registration metadata from the two policy scopes."""

from __future__ import annotations

from typing import Any

from .catalog_finance import FINANCE_SAFE_TOOL_CATALOG
from .catalog_general import (
    CONFIRM_BROWSER_STATE,
    CONFIRM_CODE_EXECUTION,
    CONFIRM_PROCESS_CONTROL,
    CONFIRM_PROCESS_EXECUTION,
    GENERAL_TOOL_CATALOG,
)
from .contracts import enrich_tool_contracts
from .policy import GENERAL_FULL_TOOLSET

__all__ = [
    "CONFIRM_BROWSER_STATE",
    "CONFIRM_CODE_EXECUTION",
    "CONFIRM_PROCESS_CONTROL",
    "CONFIRM_PROCESS_EXECUTION",
    "FINANCE_SAFE_TOOL_CATALOG",
    "GENERAL_TOOL_CATALOG",
    "SAFE_TOOL_CATALOG",
    "catalog_for_toolset",
    "registration_metadata",
    "tool_descriptions",
]

SAFE_TOOL_CATALOG = FINANCE_SAFE_TOOL_CATALOG


def catalog_for_toolset(toolset: str, *, include_general: bool = False) -> tuple[dict[str, Any], ...]:
    financial_extensions = tuple(item for item in GENERAL_TOOL_CATALOG if item.get("category") == "financial_read")
    base = (*FINANCE_SAFE_TOOL_CATALOG, *financial_extensions)
    if toolset == GENERAL_FULL_TOOLSET and include_general:
        return enrich_tool_contracts((*FINANCE_SAFE_TOOL_CATALOG, *GENERAL_TOOL_CATALOG))
    return enrich_tool_contracts(base)


def tool_descriptions() -> dict[str, str]:
    return {
        item["name"]: item["description"]
        for item in (*FINANCE_SAFE_TOOL_CATALOG, *GENERAL_TOOL_CATALOG)
    }


def registration_metadata() -> dict[str, dict[str, Any]]:
    """Finance-safe policy takes precedence for a tool shared by both catalogs."""
    return {item["name"]: dict(item) for item in (*GENERAL_TOOL_CATALOG, *FINANCE_SAFE_TOOL_CATALOG)}
