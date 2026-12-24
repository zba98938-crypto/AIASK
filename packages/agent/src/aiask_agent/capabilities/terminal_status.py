from __future__ import annotations

from typing import Any

from ..numeric import bounded_int
from ..sessions.store import AgentSessionStore
from ..terminal_backends import list_backends, sessions as terminal_backend_sessions
from ..tui import status as tui_status_payload

from .actions import _envelope


def build_terminal_status_handlers(
    *,
    session_store: AgentSessionStore,
) -> dict[str, Any]:
    async def terminal_backends(arguments: dict[str, Any]) -> dict[str, Any]:
        action = str(arguments.get("action") or "list").strip().lower()
        try:
            if action == "sessions":
                data = {
                    "sessions": terminal_backend_sessions(
                        state_path=session_store.path,
                        limit=bounded_int(arguments.get("limit"), default=200, minimum=1, maximum=1000),
                    )
                }
            elif action == "list":
                data = {"backends": list_backends()}
            else:
                raise ValueError(f"unsupported terminal backend action: {action}")
            return _envelope(True, data=data, tool_name="agent_terminal_backends", level="read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name="agent_terminal_backends", level="read_only")

    async def tui_status(_: dict[str, Any]) -> dict[str, Any]:
        return _envelope(True, data=tui_status_payload(), tool_name="agent_tui_status", level="read_only")

    return {
        "agent_terminal_backends": terminal_backends,
        "agent_tui_status": tui_status,
    }
