from __future__ import annotations

from dataclasses import dataclass
from typing import Any, AsyncIterator

from fastapi import Request

from ..intents import ActionIntentStore
from ..models.streaming import sse_events_stream as _sse_events_stream
from ..request_context import request_context_payload as _request_context_payload
from ..runtime import AgentRuntime
from ..sessions.runs import (
    _artifact_content_payload,
    _desktop_runs_payload,
    _handoff_queue_payload,
    _normalize_run_event,
    _run_trace_eval_payload,
    _session_resume_context_payload,
    _session_summary_payload,
    _workbench_summary_payload,
)
from ..sessions.store import AgentSessionStore


@dataclass(frozen=True, slots=True)
class SessionRun:
    runtime: AgentRuntime
    intent_store: ActionIntentStore

    @property
    def session_store(self) -> AgentSessionStore:
        return self.runtime.session_store

    def event_batch_from_payload(self, payload: dict[str, Any], request: Request) -> list[dict[str, Any]]:
        context = _request_context_payload(payload, headers=request.headers)
        raw_events = payload.get("events")
        events = raw_events if isinstance(raw_events, list) else [payload]
        normalized: list[dict[str, Any]] = []
        for item in list(events or [])[:200]:
            if not isinstance(item, dict):
                continue
            event = {**context, **dict(item)}
            event.setdefault("user_id", context["user_id"])
            event.setdefault("session_id", context["session_id"])
            event.setdefault("run_id", context["run_id"])
            event.setdefault("trace_id", context["trace_id"])
            event.setdefault("source", context["source"])
            normalized.append(event)
        return normalized

    def workbench_summary_payload(
        self,
        *,
        user_id: str | None = None,
        session_limit: int = 8,
        run_limit: int = 8,
    ) -> dict[str, Any]:
        return _workbench_summary_payload(
            self.runtime,
            intent_store=self.intent_store,
            user_id=user_id,
            session_limit=session_limit,
            run_limit=run_limit,
        )

    def runs_payload(
        self,
        *,
        session_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        return _desktop_runs_payload(self.runtime, session_id=session_id, status=status, limit=limit)

    def search_payload(
        self,
        *,
        query: str = "",
        q: str = "",
        session_id: str | None = None,
        user_id: str | None = None,
        limit: int = 20,
        include_archived: bool = False,
    ) -> dict[str, Any]:
        return {
            "object": "list",
            "include_archived": bool(include_archived),
            "data": self.runtime.session_store.search(
                query=query or q,
                session_id=session_id,
                user_id=user_id,
                limit=limit,
                include_archived=bool(include_archived),
            ),
        }

    def run_trace_eval_payload(self, run_id: str) -> dict[str, Any]:
        return _run_trace_eval_payload(self.runtime, run_id)

    def artifact_content_payload(self, artifact_id: str, *, max_bytes: int = 262144) -> dict[str, Any]:
        return _artifact_content_payload(self.runtime.session_store, artifact_id, max_bytes=max_bytes)

    def hermes_sessions_payload(
        self,
        *,
        user_id: str | None = None,
        limit: int = 100,
        include_archived: bool = False,
    ) -> dict[str, Any]:
        return {
            "object": "list",
            "implementation": "aiask_native",
            "include_archived": bool(include_archived),
            "data": _session_summary_payload(
                self.runtime,
                intent_store=self.intent_store,
                user_id=user_id,
                limit=limit,
                include_archived=include_archived,
            ),
        }

    def hermes_session_create_payload(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = dict(payload or {})
        user_id = str(body.get("user_id") or "local").strip() or "local"
        title = str(body.get("title") or "").strip() or None
        description = str(body.get("description") or "").strip() or None
        initial_context = str(body.get("initial_context") or "").strip() or None
        metadata: dict[str, Any] = {}
        if description:
            metadata["description"] = description
        if initial_context:
            metadata["initial_context"] = initial_context

        session_id = self.runtime.session_store.create_session(user_id=user_id, title=title, metadata=metadata or None)

        if initial_context:
            self.runtime.session_store.append_message(
                session_id,
                {
                    "role": "system",
                    "name": "desktop_initial_context",
                    "content": initial_context,
                    "metadata": {"source": "desktop_create_session"},
                },
            )

        session = self.runtime.session_store.get_session(session_id)
        assert session is not None
        summary = _session_summary_payload(
            self.runtime,
            intent_store=self.intent_store,
            user_id=user_id,
            limit=200,
            include_archived=True,
        )
        created = next((item for item in summary if str(item.get("session_id") or "") == session_id), None)
        return {
            "object": "aiask.session",
            "implementation": "aiask_native",
            "success": True,
            "data": created or {
                "session_id": session_id,
                "title": session.get("title") or session_id,
                "user_id": user_id,
                "created_at": session.get("created_at"),
                "updated_at": session.get("updated_at"),
                "message_count": self.runtime.session_store.count_session_messages(session_id),
                "status": "idle",
                "archived": False,
                "metadata": dict(session.get("metadata") or {}),
            },
        }

    def hermes_handoffs_payload(
        self,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        include_completed: bool = False,
    ) -> dict[str, Any]:
        return _handoff_queue_payload(
            self.runtime,
            user_id=user_id,
            session_id=session_id,
            status=status,
            limit=limit,
            include_completed=include_completed,
        )

    def hermes_resume_context_payload(self, session_id: str) -> dict[str, Any]:
        return _session_resume_context_payload(
            self.runtime,
            session_id,
            intent_store=self.intent_store,
        )

    async def sse_events(self, events: list[dict[str, Any]]) -> AsyncIterator[bytes]:
        async for chunk in _sse_events_stream(events, normalize_run_event=_normalize_run_event):
            yield chunk
