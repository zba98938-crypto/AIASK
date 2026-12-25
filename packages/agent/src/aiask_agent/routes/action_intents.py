from __future__ import annotations

import time
from typing import Any

from ..intents import ActionIntentStore, public_intent
from ..request_context import request_context_payload, tool_payload_with_request_context
from ..sessions.store import AgentSessionStore
from ..sessions.utils import redact_audit_text, sanitize_public_response


def _public_execution_params(params: dict[str, Any] | None) -> dict[str, Any]:
    return {
        key: value
        for key, value in dict(params or {}).items()
        if not str(key).startswith("_")
    }


def _prepare_intent(
    session_store: AgentSessionStore,
    action: str,
    params: dict[str, Any],
    request_payload: dict[str, Any],
    rationale: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Keep internal execution parameters separate from the audited request."""
    execution_params = dict(params or {})
    if action.startswith(("memory.", "learning.", "rl.", "job.", "gateway.", "webhook.")):
        execution_params.setdefault("_state_path", str(session_store.path))
    intent_payload = tool_payload_with_request_context(
        {
            "action": action,
            "params": _public_execution_params(params),
            "rationale": rationale,
            "user_id": request_payload.get("user_id"),
        },
        request_payload,
    )
    return execution_params, intent_payload


def _intent_response(
    object_name: str,
    side_effect: dict[str, Any],
    source_chain: list[str],
    *,
    data: dict[str, Any],
    error: BaseException | None = None,
) -> dict[str, Any]:
    return {
        "object": object_name,
        "success": error is None,
        "data": data,
        "error": redact_audit_text(error) if error is not None else None,
        "error_code": "ACTION_INTENT_CREATE_FAILED" if error is not None else None,
        "meta": {
            "side_effect": side_effect,
            "action_intent_required": True,
            "source_chain": source_chain,
        },
        "secrets_redacted": True,
    }


def create_external_action_intent_payload(
    *,
    intent_store: ActionIntentStore,
    session_store: AgentSessionStore,
    action: str,
    params: dict[str, Any],
    request_payload: dict[str, Any],
    headers: Any | None,
    rationale: str,
    source_chain: list[str],
    object_name: str,
) -> dict[str, Any]:
    execution_params, intent_payload = _prepare_intent(session_store, action, params, request_payload, rationale)
    context = request_context_payload(intent_payload, headers=headers)
    side_effect = {
        "level": "stateful",
        "target": action,
        "confirmation_required": True,
        "idempotent": False,
    }
    started = time.perf_counter()
    invocation = session_store.start_tool_invocation(
        tool_name="agent_action_intent_create",
        arguments=intent_payload,
        user_id=context.get("user_id"),
        session_id=context.get("session_id"),
        run_id=context.get("run_id"),
        trace_id=context.get("trace_id"),
        capability="action_intent_create",
        category="financial_stateful",
        side_effect=side_effect,
        source_chain=source_chain,
    )
    try:
        intent = intent_store.create(
            action=action,
            params=execution_params,
            user_id=context.get("user_id"),
            rationale=rationale,
            ttl_seconds=int(request_payload.get("ttl_seconds") or 86400),
        )
        intent_id = str(intent.get("intent_id") or "")
        result = _intent_response(
            object_name,
            side_effect,
            source_chain,
            data={
                "intent": public_intent(intent),
                "required_confirmation_endpoint": f"/intents/{intent_id}/confirm",
            },
        )
    except Exception as exc:
        result = _intent_response(object_name, side_effect, source_chain, data={"action": action}, error=exc)
    result = sanitize_public_response(result, max_depth=10, max_items=300, max_text=4000)
    session_store.finish_tool_invocation(
        str(invocation.get("invocation_id") or ""),
        status="succeeded" if result.get("success") else "failed",
        result=result,
        error_code=result.get("error_code"),
        error_summary=result.get("error"),
        duration_ms=int((time.perf_counter() - started) * 1000),
        action_intent_id=dict(dict(result.get("data") or {}).get("intent") or {}).get("intent_id"),
    )
    return result
