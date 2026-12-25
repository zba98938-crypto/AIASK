from __future__ import annotations

from typing import Any, Callable

from ..request_context import request_context_payload as _request_context_payload
from ..runtime import AgentRuntime
from ..sessions.audit import audited_runtime_tool_call
from ..tool_registry import SAFE_TOOL_CATALOG
from ..tool_risk import metadata_is_read_only


def _metadata_allows_read_only_desktop_call(metadata: dict[str, Any], tool_name: str) -> bool:
    return metadata_is_read_only(metadata, target=tool_name)


def _is_read_only_desktop_tool(name: str) -> bool:
    if name == "agent_tool_catalog":
        return True
    for item in SAFE_TOOL_CATALOG:
        if item.get("name") == name:
            return item.get("side_effect") == "read_only"
    return False


async def _audited_runtime_tool_call(
    selected: AgentRuntime,
    tool_name: str,
    payload: dict[str, Any],
    *,
    headers: Any | None = None,
    metadata: dict[str, Any] | None = None,
    source_chain: list[str] | None = None,
    result_guard: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return await audited_runtime_tool_call(
        selected,
        tool_name,
        payload,
        request_context_payload=_request_context_payload,
        headers=headers,
        metadata=metadata,
        source_chain=source_chain,
        result_guard=result_guard,
    )


def read_only_tool_metadata(runtime: AgentRuntime, tool_name: str) -> dict[str, Any] | None:
    """Return an allowed tool's metadata, distinguishing an empty mapping from rejection."""
    tool = runtime.tool_registry.get(tool_name)
    metadata = dict(getattr(tool, "metadata", {}) or {}) if tool else {}
    if _metadata_allows_read_only_desktop_call(metadata, tool_name) or _is_read_only_desktop_tool(tool_name):
        return metadata
    return None
