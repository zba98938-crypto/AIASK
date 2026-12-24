from __future__ import annotations

from ._fallback_request import FallbackRequestHandler
from .intents import public_intents
from .server_http_utils import query_bool as _query_bool
from .sessions.runs import _artifact_content_payload, _run_trace_eval_payload


def serve_records(handler: FallbackRequestHandler, path: str, query: dict[str, list[str]]) -> bool:
    runtime = handler._resources.runtime
    if path == "/v1/search":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        q = (query.get("query") or query.get("q") or [""])[0]
        handler._send_json(
            200,
            {
                "object": "list",
                "include_archived": _query_bool(query, "include_archived"),
                "data": runtime.session_store.search(
                    query=q,
                    session_id=(query.get("session_id") or [None])[0],
                    user_id=(query.get("user_id") or [None])[0],
                    limit=int((query.get("limit") or ["20"])[0]),
                    include_archived=_query_bool(query, "include_archived"),
                ),
            },
        )
        return True
    if path.startswith("/v1/artifacts/"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        if path.endswith("/content"):
            parts = path.strip("/").split("/")
            artifact_id = parts[2] if len(parts) >= 3 else ""
            try:
                handler._send_json(
                    200,
                    _artifact_content_payload(
                        runtime.session_store,
                        artifact_id,
                        max_bytes=int((query.get("max_bytes") or ["262144"])[0]),
                    ),
                )
            except FileNotFoundError as exc:
                handler._send_error_json(404, str(exc), code="not_found")
            return True
        artifact_id = path.rsplit("/", 1)[-1].strip()
        item = runtime.session_store.get_artifact(artifact_id)
        if item is None:
            handler._send_error_json(404, f"artifact not found: {artifact_id}", code="not_found")
            return True
        handler._send_json(200, {"object": "artifact", **item})
        return True
    if path.startswith("/v1/sources/"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        source_id = path.rsplit("/", 1)[-1].strip()
        item = runtime.session_store.get_source(source_id)
        if item is None:
            handler._send_error_json(404, f"source not found: {source_id}", code="not_found")
            return True
        handler._send_json(200, {"object": "source", **item})
        return True
    if path.startswith("/v1/tool-invocations/"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        invocation_id = path.rsplit("/", 1)[-1].strip()
        item = runtime.session_store.get_tool_invocation(invocation_id)
        if item is None:
            handler._send_error_json(404, f"tool invocation not found: {invocation_id}", code="not_found")
            return True
        handler._send_json(200, {"object": "tool_invocation", **item})
        return True
    return False


def serve_sessions(handler: FallbackRequestHandler, path: str, query: dict[str, list[str]]) -> bool:
    runtime = handler._resources.runtime
    if path.startswith("/v1/sessions/") and path.endswith("/artifacts"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        parts = path.strip("/").split("/")
        session_id = parts[2] if len(parts) >= 3 else ""
        handler._send_json(
            200,
            {
                "object": "list",
                "session_id": session_id,
                "data": runtime.session_store.list_artifacts(
                    session_id=session_id,
                    kind=(query.get("kind") or [None])[0],
                    limit=int((query.get("limit") or ["100"])[0]),
                ),
            },
        )
        return True
    if path.startswith("/v1/sessions/") and path.endswith("/sources"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        parts = path.strip("/").split("/")
        session_id = parts[2] if len(parts) >= 3 else ""
        handler._send_json(
            200,
            {
                "object": "list",
                "session_id": session_id,
                "data": runtime.session_store.list_sources(
                    session_id=session_id,
                    source_type=(query.get("source_type") or [None])[0],
                    limit=int((query.get("limit") or ["100"])[0]),
                ),
            },
        )
        return True
    if path.startswith("/v1/sessions/") and path.endswith("/messages"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        parts = path.strip("/").split("/")
        session_id = parts[2] if len(parts) >= 3 else ""
        handler._send_json(
            200,
            {
                "object": "list",
                "session_id": session_id,
                "data": runtime.session_store.list_session_messages(
                    session_id,
                    limit=int((query.get("limit") or ["200"])[0]),
                ),
            },
        )
        return True
    return False


def serve_runs(handler: FallbackRequestHandler, path: str, query: dict[str, list[str]]) -> bool:
    runtime = handler._resources.runtime
    if path.startswith("/v1/runs/") and (path.endswith("/events") or path.endswith("/events/stream")):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        run_id = path.strip("/").split("/")[2]
        last_id = int(handler.headers.get("Last-Event-ID") or (query.get("after") or ["0"])[0] or 0)
        events = runtime.session_store.list_run_events(run_id, after_event_id=last_id)
        handler._send_sse(events)
        return True
    if path.startswith("/v1/runs/") and path.endswith("/artifacts"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        run_id = path.strip("/").split("/")[2]
        handler._send_json(
            200,
            {
                "object": "list",
                "run_id": run_id,
                "data": runtime.session_store.list_artifacts(
                    run_id=run_id,
                    kind=(query.get("kind") or [None])[0],
                    limit=int((query.get("limit") or ["100"])[0]),
                ),
            },
        )
        return True
    if path.startswith("/v1/runs/") and path.endswith("/sources"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        run_id = path.strip("/").split("/")[2]
        handler._send_json(
            200,
            {
                "object": "list",
                "run_id": run_id,
                "data": runtime.session_store.list_sources(
                    run_id=run_id,
                    source_type=(query.get("source_type") or [None])[0],
                    limit=int((query.get("limit") or ["100"])[0]),
                ),
            },
        )
        return True
    if path.startswith("/v1/runs/") and path.endswith("/trace-eval"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        run_id = path.strip("/").split("/")[2]
        try:
            handler._send_json(200, _run_trace_eval_payload(runtime, run_id))
        except FileNotFoundError as exc:
            handler._send_error_json(404, str(exc), code="not_found")
        return True
    if path.startswith("/v1/runs/") and path.endswith("/tool-invocations"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        run_id = path.strip("/").split("/")[2]
        handler._send_json(
            200,
            {
                "object": "list",
                "run_id": run_id,
                "data": runtime.session_store.list_tool_invocations(
                    run_id=run_id,
                    limit=int((query.get("limit") or ["100"])[0]),
                ),
            },
        )
        return True
    if path.startswith("/v1/runs/"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        run_id = path.rsplit("/", 1)[-1].strip()
        item = runtime.session_store.get_run(run_id)
        if item is None:
            handler._send_error_json(404, f"run not found: {run_id}", code="not_found")
            return True
        handler._send_json(200, {"object": "run", **item})
        return True
    return False


def serve_jobs_and_intents(handler: FallbackRequestHandler, path: str, query: dict[str, list[str]]) -> bool:
    runtime = handler._resources.runtime
    intent_executor = handler._resources.intent_executor
    if path == "/v1/jobs":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        handler._send_json(200, {"object": "list", "data": runtime.job_store.list()})
        return True
    if path.startswith("/v1/jobs/") and path.endswith("/runs"):
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        job_id = path.strip("/").split("/")[2]
        limit = int((query.get("limit") or ["100"])[0])
        handler._send_json(200, {"object": "list", "job_id": job_id, "data": runtime.job_store.list_runs(job_id, limit=limit)})
        return True
    if path == "/intents":
        if not handler._api_authorized():
            handler._send_error_json(401, "unauthorized", code="unauthorized")
            return True
        handler._send_json(
            200,
            {
                "object": "list",
                "data": public_intents(
                    intent_executor.store.list(
                        status=(query.get("status") or [None])[0],
                        limit=int((query.get("limit") or ["100"])[0]),
                    )
                ),
                "secrets_redacted": True,
            },
        )
        return True
    return False
