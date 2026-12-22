from __future__ import annotations

from typing import Any

from ..control_context import control_context_active
from ..numeric import bounded_int
from ..sessions.store import AgentSessionStore

from .actions import _control_context_required_envelope, _envelope


def build_handoff_handlers(
    *,
    session_store: AgentSessionStore,
) -> dict[str, Any]:
    async def session_handoff(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_session_handoff"
        action = str(arguments.get("action") or "status").strip().lower()
        runtime_context = dict(arguments.get("_aiask_runtime_context") or {})

        def _scope_violation(message: str) -> dict[str, Any]:
            payload = _envelope(
                False,
                error=message,
                tool_name=tool,
                level="stateful",
                target=str(arguments.get("session_id") or arguments.get("handoff_id") or "session_handoff"),
                idempotent=False,
            )
            payload["error_code"] = "SESSION_HANDOFF_SCOPE_VIOLATION"
            payload["meta"]["session_handoff_guard"] = {
                "blocked": True,
                "reason": "runtime_context_scope_mismatch",
            }
            return payload

        try:
            if action == "request":
                if not runtime_context and not control_context_active():
                    return _control_context_required_envelope(
                        tool_name=tool,
                        action="session_handoff.request",
                        level="stateful",
                        target=str(arguments.get("session_id") or "session_handoff"),
                        reason="Session handoff requests outside the active runtime require a local control-token route.",
                    )
                runtime_session_id = str(runtime_context.get("session_id") or "").strip()
                requested_session_id = str(arguments.get("session_id") or runtime_session_id or "default").strip() or "default"
                if runtime_session_id and requested_session_id != runtime_session_id:
                    return _scope_violation("session handoff request cannot target a different session than the active runtime")
                runtime_user_id = str(runtime_context.get("user_id") or "").strip()
                requested_user_id = str(arguments.get("user_id") or runtime_user_id or "").strip()
                if runtime_user_id and requested_user_id and requested_user_id != runtime_user_id:
                    return _scope_violation("session handoff request cannot target a different user than the active runtime")
                metadata = dict(arguments.get("metadata") or {})
                if runtime_context:
                    metadata.update(
                        {
                            "handoff_kind": "ownership_transfer",
                            "source_session_id": runtime_context.get("session_id"),
                            "source_run_id": runtime_context.get("run_id"),
                            "source_trace_id": runtime_context.get("trace_id"),
                            "source_tool_call_id": runtime_context.get("parent_tool_call_id"),
                            "context_snapshot_id": runtime_context.get("context_snapshot_id"),
                        }
                    )
                item = session_store.request_handoff(
                    session_id=requested_session_id,
                    user_id=requested_user_id or None,
                    target=arguments.get("target"),
                    reason=arguments.get("reason"),
                    summary=arguments.get("summary"),
                    metadata=metadata,
                )
                session_store.set_session_handoff_state(
                    str(item.get("session_id") or "default"),
                    status="pending",
                    handoff_id=item.get("handoff_id"),
                    target=item.get("target"),
                    source_run_id=metadata.get("source_run_id"),
                    source_tool_call_id=metadata.get("source_tool_call_id"),
                    context_snapshot_id=metadata.get("context_snapshot_id"),
                    summary=item.get("summary"),
                    reason=item.get("reason"),
                    metadata=metadata,
                )
                item = session_store.get_handoff(str(item.get("handoff_id") or "")) or item
                data = {"handoff": item}
                level = "stateful"
            elif action == "status":
                handoff_id = str(arguments.get("handoff_id") or "").strip()
                if handoff_id:
                    data = {"handoff": session_store.get_handoff(handoff_id)}
                else:
                    items = session_store.list_handoffs(
                        session_id=arguments.get("session_id"),
                        limit=bounded_int(arguments.get("limit"), default=20, minimum=1, maximum=1000),
                    )
                    data = {"handoffs": items, "latest": items[0] if items else None}
                level = "read_only"
            elif action == "list":
                data = {
                    "handoffs": session_store.list_handoffs(
                        session_id=arguments.get("session_id"),
                        limit=bounded_int(arguments.get("limit"), default=100, minimum=1, maximum=1000),
                    )
                }
                level = "read_only"
            elif action in {"complete", "fail"}:
                if not runtime_context and not control_context_active():
                    return _control_context_required_envelope(
                        tool_name=tool,
                        action=f"session_handoff.{action}",
                        level="stateful",
                        target=str(arguments.get("handoff_id") or "session_handoff"),
                        reason="Session handoff lifecycle changes outside the active runtime require a local control-token route.",
                    )
                existing = session_store.get_handoff(str(arguments.get("handoff_id") or ""))
                runtime_session_id = str(runtime_context.get("session_id") or "").strip()
                if runtime_session_id and existing and str(existing.get("session_id") or "") != runtime_session_id:
                    return _scope_violation("session handoff lifecycle action cannot target a different session than the active runtime")
                status = "completed" if action == "complete" else "failed"
                handoff = session_store.update_handoff(
                    str(arguments.get("handoff_id") or ""),
                    status=status,
                    metadata=dict(arguments.get("metadata") or {}),
                )
                session_store.set_session_handoff_state(
                    str(handoff.get("session_id") or "default"),
                    status=status,
                    handoff_id=handoff.get("handoff_id"),
                    target=handoff.get("target"),
                    source_run_id=dict(handoff.get("metadata") or {}).get("source_run_id"),
                    source_tool_call_id=dict(handoff.get("metadata") or {}).get("source_tool_call_id"),
                    context_snapshot_id=dict(handoff.get("metadata") or {}).get("context_snapshot_id"),
                    summary=handoff.get("summary"),
                    reason=handoff.get("reason"),
                    metadata=dict(handoff.get("metadata") or {}),
                )
                data = {
                    "handoff": handoff,
                    "handoff_state": dict((session_store.get_session(str(handoff.get("session_id") or "")) or {}).get("metadata") or {}).get("handoff_state"),
                }
                level = "stateful"
            else:
                raise ValueError(f"unsupported session handoff action: {action}")
            return _envelope(True, data=data, tool_name=tool, level=level, target=str(arguments.get("session_id") or arguments.get("handoff_id") or ""), idempotent=level == "read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="stateful", idempotent=False)

    return {
        "agent_session_handoff": session_handoff,
    }
