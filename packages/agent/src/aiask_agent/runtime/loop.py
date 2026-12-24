from __future__ import annotations

import asyncio
import inspect
import os
import time
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import uuid4

from .cleanup import PendingCleanup
from .code_tools import _RuntimeCodeToolsMixin
from .handoff import _RuntimeHandoffMixin
from .jobs import _RuntimeJobsMixin
from .tool_calling import _RuntimeToolCallingMixin
from ..context import ContextManager
from ..context_references import build_context_reference_message
from ..env_config import load_project_env
from ..evidence import extract_tool_evidence
from ..json_utils import dumps_json
from ..sessions.memory import FinancialMemoryStore
from ..models.client import ModelClient, ModelResponse, build_model_client_from_env
from ..numeric import bounded_float, bounded_int
from ..planner import TaskPlanner
from ..plugin_runtime import NativePluginManager
from ..recovery import retry_async
from ..scheduler import AgentJobStore, BackgroundScheduler
from ..sessions.store import AgentSessionStore, now_iso
from ..sessions.utils import redact_audit_text
from ..sessions.todo import FinancialTodoStore
from ..tool_guardrails import ToolLoopGuardrails, attach_guardrail_metadata
from ..tool_registry import AgentToolRegistry, aiask_envelope, build_default_tool_registry
from ..tool_risk import metadata_is_read_only


@dataclass
class AgentRunResult:
    response_id: str
    session_id: str
    run_id: str
    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    audit_events: list[dict[str, Any]] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    status: str = "completed"
    context_summary_id: str | None = None
    context_snapshot_id: str | None = None
    planner_steps: list[dict[str, Any]] = field(default_factory=list)
    subruns: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AgentRuntime(_RuntimeHandoffMixin, _RuntimeToolCallingMixin, _RuntimeCodeToolsMixin, _RuntimeJobsMixin):
    def __init__(
        self,
        *,
        model_client: ModelClient | None = None,
        tool_registry: AgentToolRegistry | None = None,
        session_store: AgentSessionStore | None = None,
        context_manager: ContextManager | None = None,
        planner: TaskPlanner | None = None,
        model: str | None = None,
        max_iterations: int | None = None,
        model_timeout_seconds: float | None = None,
        tool_timeout_seconds: float | None = None,
        retry_attempts: int | None = None,
        owns_resources: bool = True,
    ) -> None:
        load_project_env()
        self._owns_resources = owns_resources
        self.model_client = model_client or build_model_client_from_env()
        self.session_store = session_store or AgentSessionStore()
        self.session_store.ensure_ready()
        self.tool_registry = tool_registry or build_default_tool_registry(session_store=self.session_store)
        self.context_manager = context_manager or ContextManager(
            model_client=self.model_client,
            memory_store=FinancialMemoryStore(self.session_store.path)
        )
        self.planner = planner or TaskPlanner(todo_store=FinancialTodoStore(self.session_store.path))
        self.model = model or os.getenv("AIASK_AGENT_MODEL", "gpt-4.1-mini")
        self.max_iterations = bounded_int(
            max_iterations if max_iterations is not None else os.getenv("AIASK_AGENT_MAX_ITERATIONS", "8"),
            default=8,
            minimum=1,
        )
        self.model_timeout_seconds = bounded_float(
            model_timeout_seconds if model_timeout_seconds is not None else os.getenv("AIASK_AGENT_MODEL_TIMEOUT", "120"),
            default=120.0,
            minimum=1.0,
            maximum=3600.0,
        )
        self.tool_timeout_seconds = bounded_float(
            tool_timeout_seconds if tool_timeout_seconds is not None else os.getenv("AIASK_AGENT_TOOL_TIMEOUT", "120"),
            default=120.0,
            minimum=1.0,
            maximum=3600.0,
        )
        self.retry_attempts = bounded_int(
            retry_attempts if retry_attempts is not None else os.getenv("AIASK_AGENT_RETRY_ATTEMPTS", "3"),
            default=3,
            minimum=1,
        )
        self.job_store = AgentJobStore(self.session_store.path)
        self.scheduler = BackgroundScheduler(runtime=self, store=self.job_store)
        self.plugin_manager = NativePluginManager()
        self.subruns: list[dict[str, Any]] = []
        self._register_runtime_bound_tools()
        if owns_resources and os.getenv("AIASK_AGENT_ENABLE_CRON", "").strip().lower() in {"1", "true", "yes", "on"}:
            self.scheduler.start()
        self._closed = False
        self._retired = PendingCleanup()
        self._shutdown: asyncio.Task[None] | None = None

    def _stop_scheduler(self) -> None:
        if not self._closed:
            self._closed = True
            self.scheduler.stop()

    async def _close_model(self) -> None:
        closer = getattr(self.model_client, "aclose", None) or getattr(self.model_client, "close", None)
        if callable(closer):
            result = closer()
            if inspect.isawaitable(result):
                await result

    async def _close_resources(self) -> None:
        async with AsyncExitStack() as cleanup:
            if self._owns_resources:
                cleanup.callback(self.session_store.close)
                cleanup.push_async_callback(self._close_model)
            # A borrowed runtime owns its registry but shares the base model and store.
            cleanup.push_async_callback(self.tool_registry.aclose)
            await self._retired.drain()

    async def aclose(self) -> None:
        if self._shutdown is not None:
            await self._shutdown
        elif not self._closed:
            self._stop_scheduler()
            await self._close_resources()

    def close(self) -> asyncio.Task[None] | None:
        if self._closed:
            return self._shutdown
        self._stop_scheduler()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self._close_resources())
        else:
            self._shutdown = loop.create_task(self._close_resources())
        return self._shutdown

    def refresh_tool_registry(self) -> asyncio.Task[None] | None:
        if self._closed:
            raise RuntimeError("cannot refresh a closed runtime")
        previous = self.tool_registry
        self.tool_registry = build_default_tool_registry(
            intent_store=previous.intent_store,
            session_store=self.session_store,
        )
        self._register_runtime_bound_tools()
        return self._retired.start(previous.aclose())

    async def __aenter__(self) -> "AgentRuntime":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    def _run_cancel_requested(self, run_id: str) -> bool:
        """Check for API cancellation or an external cancellation recorded directly on a run."""
        getter = getattr(self.session_store, "get_run", None)
        if not callable(getter):
            return False
        try:
            item = getter(run_id)
        except Exception:
            return False
        if not isinstance(item, dict):
            return False
        return str(item.get("status") or "").strip().lower() in {"cancelling", "cancelled"}

    async def run(
        self,
        messages: list[dict[str, Any]],
        *,
        session_id: str | None = None,
        user_id: str | None = None,
        stream: bool = False,
    ) -> AgentRunResult:
        self.subruns = []
        sid = self.session_store.create_session(session_id=session_id, user_id=user_id)
        metadata = {
            "user_id": user_id,
            "trace_id": f"trace_{uuid4().hex}",
            "message_count": len(messages or []),
            "stream": bool(stream),
        }
        run_id = self.session_store.create_run(sid, {**metadata, "started_at": now_iso()}, running=True)
        run_result = AgentRunResult(
            response_id=f"resp_{uuid4().hex}", session_id=sid, run_id=run_id, content="", status="running",
        )
        try:
            failure = await self._run_turn(messages, run_result, metadata)
        except (asyncio.CancelledError, Exception) as exc:
            # Preparation errors and cancellation propagate to callers. Record
            # their outcome in the same transaction used for normal responses.
            cancelled = isinstance(exc, asyncio.CancelledError)
            failure = None if cancelled else redact_audit_text(exc)
            run_result.status = "cancelled" if cancelled else "failed"
            if cancelled:
                run_result.content = run_result.content or "Agent run cancelled."
            else:
                run_result.content = f"Agent run failed: {failure}"
            try:
                self.session_store.finalize_run({**run_result.to_dict(), **metadata}, error=failure)
            except Exception as write_error:
                exc.add_note(f"Could not finalize run {run_id}: {redact_audit_text(write_error)}")
            raise

        payload = self.session_store.finalize_run({**run_result.to_dict(), **metadata}, error=failure)
        run_result.status = payload["status"]
        run_result.events = payload["events"]
        run_result.audit_events = payload["audit_events"]
        return run_result

    async def _run_turn(
        self,
        messages: list[dict[str, Any]],
        run_result: AgentRunResult,
        metadata: dict[str, Any],
    ) -> str | None:
        """Populate one response and return any handled model or tool failure."""
        sid, run_id = run_result.session_id, run_result.run_id
        user_id, trace_id, stream = metadata["user_id"], metadata["trace_id"], metadata["stream"]
        audit_events = run_result.audit_events
        persisted_events = run_result.events

        def emit(event_type: str, payload: dict[str, Any] | None = None) -> None:
            event = self.session_store.append_run_event(run_id, event_type, dict(payload or {}))
            persisted_events.append(event)
            audit_events.append({**dict(event.get("data") or {}), "event": event_type, "run_id": run_id, "created_at": event["created_at"]})

        emit("run.started", {"session_id": sid, "user_id": user_id, "trace_id": trace_id, "stream": bool(stream)})
        try:
            for plugin_event in await self.plugin_manager.on_session_start(session_id=sid, run_id=run_id):
                emit("plugin.hook", plugin_event)
        except Exception as exc:
            emit("plugin.hook_failed", {"hook": "on_session_start", "error": str(exc)})
        for message in list(messages or []):
            normalized = self._normalize_message(message)
            self.session_store.append_message(sid, normalized)

        handoff_state = self.session_store.consume_session_handoff_state(sid, run_id=run_id, trace_id=trace_id)
        handoff_resumed = False
        if not handoff_state:
            handoff_state = self._active_session_handoff_state(sid)
            handoff_resumed = bool(handoff_state)
        handoff_context_message: dict[str, Any] | None = None
        if handoff_state:
            if handoff_resumed:
                emit(
                    "handoff.resumed",
                    {
                        "handoff_id": handoff_state.get("handoff_id"),
                        "target": handoff_state.get("target"),
                        "context_snapshot_id": handoff_state.get("context_snapshot_id"),
                        "source_run_id": handoff_state.get("source_run_id"),
                    },
                )
            else:
                emit(
                    "handoff.activated",
                    {
                        "handoff_id": handoff_state.get("handoff_id"),
                        "target": handoff_state.get("target"),
                        "context_snapshot_id": handoff_state.get("context_snapshot_id"),
                        "source_run_id": handoff_state.get("source_run_id"),
                    },
                )
            handoff_context_message = {
                "role": "system",
                "name": "handoff_state",
                "content": (
                    f"AIASK session handoff is {'resumed' if handoff_resumed else 'active'} for this turn.\n"
                    f"target={handoff_state.get('target') or 'unspecified'}\n"
                    f"handoff_id={handoff_state.get('handoff_id') or 'unknown'}\n"
                    f"context_snapshot_id={handoff_state.get('context_snapshot_id') or 'none'}\n"
                    f"reason={handoff_state.get('reason') or ''}\n"
                    f"summary={handoff_state.get('summary') or ''}"
                ),
                "metadata": {"handoff_state": handoff_state},
            }
        handoff_policy = self._handoff_specialist_policy(handoff_state)
        handoff_policy_message: dict[str, Any] | None = None
        active_model_tools = self.tool_registry.openai_tools()
        if handoff_policy:
            active_model_tools = self._model_tools_for_handoff_policy(handoff_policy)
            advertised_tools = self._openai_tool_names(active_model_tools)
            handoff_policy = {
                **handoff_policy,
                "advertised_tools": advertised_tools,
                "advertised_tool_count": len(advertised_tools),
            }
            emit(
                "handoff.policy_applied",
                {
                    "target": handoff_policy.get("target"),
                    "policy_id": handoff_policy.get("policy_id"),
                    "role": handoff_policy.get("role"),
                    "requested_toolset": handoff_policy.get("requested_toolset"),
                    "effective_toolset": handoff_policy.get("effective_toolset"),
                    "preferred_tools": handoff_policy.get("preferred_tools"),
                    "advertised_tools": advertised_tools,
                    "filtered": bool(handoff_policy.get("filtered")),
                },
            )
            handoff_policy_message = {
                "role": "system",
                "name": "handoff_specialist_policy",
                "content": self._handoff_policy_message(handoff_policy),
                "metadata": {"handoff_policy": handoff_policy},
            }

        context_message, context_reference_records = build_context_reference_message(
            messages=[dict(item) for item in messages if isinstance(item, dict)],
            store=self.session_store,
            session_id=sid,
            run_id=run_id,
            trace_id=trace_id,
            user_id=user_id,
        )
        if context_reference_records:
            emit(
                "context.references_resolved",
                {
                    "count": len(context_reference_records),
                    "sources": [
                        {
                            "source_id": item.get("source_id"),
                            "title": item.get("title"),
                            "url": item.get("url"),
                        }
                        for item in context_reference_records
                        if item.get("source_id")
                    ],
                    "artifacts": [
                        {
                            "artifact_id": item.get("artifact_id"),
                            "kind": item.get("kind"),
                            "title": item.get("title"),
                            "path": item.get("path"),
                        }
                        for item in context_reference_records
                        if item.get("artifact_id")
                    ],
                },
            )
        extra_context_messages = [item for item in (handoff_context_message, handoff_policy_message, context_message) if item]
        working_messages = self._build_context(sid, extra_system_messages=extra_context_messages)
        planner_result = self.planner.plan(messages=working_messages, session_id=sid, user_id=user_id)
        planner_steps = planner_result.steps
        if planner_steps:
            emit("planner.plan_created", {"steps": planner_steps})
            if planner_result.prompt_message:
                insert_at = 1 if working_messages and working_messages[0].get("role") == "system" else 0
                working_messages.insert(insert_at, planner_result.prompt_message)
        snapshot_message_rows = self.session_store.list_session_messages(sid, limit=2000)
        snapshot_source_message_ids = [str(item.get("id")) for item in snapshot_message_rows if item.get("id") is not None]
        estimated_tokens_before_context = self._estimate_tokens(working_messages)
        context_result = await self.context_manager.prepare(working_messages, user_id=user_id)
        context_summary_id = context_result.summary_id
        estimated_tokens_after_context = self._estimate_tokens(context_result.messages)
        if context_result.compacted:
            emit(
                "context.compacted",
                {
                    "context_summary_id": context_summary_id,
                    "estimated_tokens_before": estimated_tokens_before_context,
                    "estimated_tokens_after": estimated_tokens_after_context,
                },
            )
            self.session_store.append_message(
                sid,
                {
                    "role": "system",
                    "name": "context_summary",
                    "content": context_result.summary or "",
                    "metadata": {"context_summary_id": context_summary_id},
                },
            )
            working_messages = context_result.messages
        context_snapshot_id: str | None = None
        try:
            context_source_ids = [
                str(item.get("source_id"))
                for item in context_reference_records
                if item.get("source_id")
            ]
            context_artifact_ids = [
                str(item.get("artifact_id"))
                for item in context_reference_records
                if item.get("artifact_id")
            ]
            risk_flags: list[str] = []
            if context_result.compacted:
                risk_flags.append("lossy_compression")
                if estimated_tokens_after_context >= estimated_tokens_before_context:
                    risk_flags.append("token_estimate_not_reduced")
            if any(item.get("error") for item in context_reference_records):
                risk_flags.append("unresolved_reference")
            snapshot = self.session_store.record_context_snapshot(
                session_id=sid,
                user_id=user_id,
                run_id=run_id,
                trace_id=trace_id,
                context_summary_id=context_summary_id,
                policy="runtime_prepare",
                compacted=context_result.compacted,
                message_count=len(context_result.messages),
                source_message_ids=snapshot_source_message_ids,
                source_ids=context_source_ids,
                artifact_ids=context_artifact_ids,
                token_estimate_before=estimated_tokens_before_context,
                token_estimate_after=estimated_tokens_after_context,
                summary=context_result.summary,
                summary_model=self.model if context_result.compacted else None,
                risk_flags=risk_flags,
                metadata={
                    "context_reference_count": len(context_reference_records),
                    "context_reference_message": bool(context_message),
                    "handoff_policy": handoff_policy,
                    "compaction_policy": {
                        "max_tokens": self.context_manager.max_tokens,
                        "head_messages": self.context_manager.head_messages,
                        "tail_messages": self.context_manager.tail_messages,
                    },
                    "role_counts": self._message_role_counts(context_result.messages),
                },
            )
            context_snapshot_id = str(snapshot.get("snapshot_id") or "") or None
            emit(
                "context.snapshot_created",
                {
                    "context_snapshot_id": context_snapshot_id,
                    "context_summary_id": context_summary_id,
                    "compacted": context_result.compacted,
                    "message_count": len(context_result.messages),
                    "source_count": len(context_source_ids),
                    "artifact_count": len(context_artifact_ids),
                    "risk_flags": risk_flags,
                },
            )
        except Exception as exc:
            emit("context.snapshot_failed", {"error": str(exc)})
        run_result.messages = working_messages
        run_result.context_summary_id = context_summary_id
        run_result.context_snapshot_id = context_snapshot_id
        run_result.planner_steps = planner_steps
        all_tool_calls = run_result.tool_calls
        total_usage = run_result.usage
        final_content = ""
        status = "completed"
        failure: str | None = None
        explicit_tool_directive_used = False
        tool_guardrails = ToolLoopGuardrails()
        guardrail_halt: dict[str, Any] | None = None

        try:
            for iteration in range(1, self.max_iterations + 1):
                # Cooperative cancellation. `/v1/runs/{id}/cancel` used to only
                # rewrite the stored status: the run kept executing and then
                # overwrote "cancelled" with its own terminal status at the end.
                if self._run_cancel_requested(run_id):
                    status = "cancelled"
                    final_content = final_content or "Agent run cancelled."
                    break
                model_started = time.perf_counter()
                emit("model.started", {"iteration": iteration, "model": self.model})

                async def call_model() -> Any:
                    nonlocal explicit_tool_directive_used
                    if not explicit_tool_directive_used:
                        explicit_tool_call = self._explicit_tool_call_from_context(working_messages)
                        if explicit_tool_call:
                            explicit_tool_directive_used = True
                            emit(
                                "tool.directive_detected",
                                {
                                    "tool": explicit_tool_call["function"]["name"],
                                    "tool_call_id": explicit_tool_call["id"],
                                    "iteration": iteration,
                                },
                            )
                            return ModelResponse(content="", tool_calls=[explicit_tool_call], usage={})
                    model_messages, plugin_events = await self.plugin_manager.pre_llm_call(
                        messages=working_messages,
                        model=self.model,
                        tools=active_model_tools,
                    )
                    for plugin_event in plugin_events:
                        emit("plugin.hook", plugin_event)
                    return await asyncio.wait_for(
                        self.model_client.complete(
                            messages=model_messages,
                            tools=active_model_tools,
                            model=self.model,
                        ),
                        timeout=self.model_timeout_seconds,
                    )

                model_response = await retry_async(
                    call_model,
                    attempts=self.retry_attempts,
                    audit_events=audit_events,
                    event_factory=lambda event: emit("model.retry", event),
                )
                try:
                    for plugin_event in await self.plugin_manager.post_llm_call(
                        messages=working_messages,
                        model=self.model,
                        response={
                            "content": model_response.content,
                            "tool_calls": model_response.tool_calls,
                            "usage": model_response.usage,
                        },
                    ):
                        emit("plugin.hook", plugin_event)
                except Exception as exc:
                    emit("plugin.hook_failed", {"hook": "post_llm_call", "error": str(exc)})
                emit(
                    "model.completed",
                    {
                        "iteration": iteration,
                        "latency_ms": int((time.perf_counter() - model_started) * 1000),
                        "tool_call_count": len(model_response.tool_calls),
                    },
                )
                total_usage = self._merge_usage(total_usage, model_response.usage)
                run_result.usage = total_usage
                # Cancellation can arrive while the model is awaiting its response.
                # Do not start the returned tools or persist a late assistant turn.
                if self._run_cancel_requested(run_id):
                    status = "cancelled"
                    final_content = final_content or "Agent run cancelled."
                    break
                if model_response.content:
                    emit("model.delta", {"iteration": iteration, "content": model_response.content})
                elif not model_response.tool_calls:
                    emit("model.empty_response", {"iteration": iteration})
                assistant_message = {
                    "role": "assistant",
                    "content": model_response.content,
                }
                if model_response.tool_calls:
                    assistant_message["tool_calls"] = model_response.tool_calls
                working_messages.append(assistant_message)
                self.session_store.append_message(sid, assistant_message)
                final_content = model_response.content or final_content

                if not model_response.tool_calls:
                    break

                for call in model_response.tool_calls:
                    tool_name, arguments, args_corrected = self._parse_tool_call(call)
                    tool_call_record = {
                        "id": call.get("id") or f"call_{uuid4().hex[:12]}",
                        "name": tool_name,
                        "arguments": arguments,
                    }
                    if args_corrected:
                        emit(
                            "tool.arguments_corrected",
                            {
                                "tool": tool_name,
                                "tool_call_id": tool_call_record["id"],
                                "iteration": iteration,
                            },
                        )
                    tool_started = time.perf_counter()
                    blocked, plugin_events = await self.plugin_manager.pre_tool_call(
                        tool_name=tool_name,
                        arguments=arguments,
                        session_id=sid,
                        run_id=run_id,
                    )
                    for plugin_event in plugin_events:
                        emit("plugin.hook", plugin_event)
                    if blocked:
                        result = aiask_envelope(
                            False,
                            data={"block": blocked},
                            error=str(blocked.get("reason") or "blocked by plugin hook"),
                            tool_name=tool_name,
                            source_chain=["aiask_agent.plugin_runtime"],
                            error_code="PLUGIN_HOOK_BLOCKED",
                        )
                        self.session_store.start_tool_invocation(
                            tool_name=tool_name,
                            arguments=arguments,
                            user_id=user_id,
                            session_id=sid,
                            run_id=run_id,
                            trace_id=trace_id,
                            invocation_id=tool_call_record["id"],
                            source_chain=["aiask_agent.runtime", "aiask_agent.plugin_runtime"],
                        )
                        self.session_store.finish_tool_invocation(
                            tool_call_record["id"],
                            status="blocked",
                            result=result,
                            error_code=result.get("error_code"),
                            error_summary=result.get("error"),
                            duration_ms=int((time.perf_counter() - tool_started) * 1000),
                        )
                        tool_call_record["result"] = result
                        all_tool_calls.append(tool_call_record)
                        emit(
                            "tool.blocked",
                            {
                                "tool": tool_name,
                                "tool_call_id": tool_call_record["id"],
                                "plugin": blocked.get("plugin"),
                                "reason": blocked.get("reason"),
                            },
                        )
                        working_messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tool_call_record["id"],
                                "name": tool_name,
                                "content": dumps_json(result, ensure_ascii=False),
                            }
                        )
                        self.session_store.append_message(sid, working_messages[-1])
                        continue
                    emit(
                        "tool.started",
                        {
                            "tool": tool_name,
                            "tool_call_id": tool_call_record["id"],
                            "iteration": iteration,
                        },
                    )
                    tool_metadata = dict(getattr(self.tool_registry.get(tool_name), "metadata", {}) or {})
                    self.session_store.start_tool_invocation(
                        tool_name=tool_name,
                        arguments=arguments,
                        user_id=user_id,
                        session_id=sid,
                        run_id=run_id,
                        trace_id=trace_id,
                        invocation_id=tool_call_record["id"],
                        capability=tool_metadata.get("capability"),
                        category=tool_metadata.get("category"),
                        side_effect=tool_metadata.get("side_effect"),
                        source_chain=["aiask_agent.runtime", "aiask_agent.tool_registry"],
                    )

                    execution_arguments = arguments
                    if tool_name in {
                        "agent_terminal",
                        "agent_process",
                        "agent_execute_python",
                        "agent_delegate_task",
                        "agent_session_handoff",
                        "agent_todo_set",
                        "agent_todo_list",
                        "agent_todo",
                        "agent_subgoal",
                    }:
                        execution_arguments = {
                            **arguments,
                            "_aiask_runtime_context": {
                                "user_id": user_id,
                                "session_id": sid,
                                "run_id": run_id,
                                "trace_id": trace_id,
                                "parent_tool_call_id": tool_call_record["id"],
                                "context_snapshot_id": context_snapshot_id,
                            },
                        }

                    async def call_tool() -> dict[str, Any]:
                        return await asyncio.wait_for(
                            self.tool_registry.call_tool(tool_name, execution_arguments),
                            timeout=self.tool_timeout_seconds,
                        )

                    result = await retry_async(
                        call_tool,
                        attempts=self.retry_attempts
                        if metadata_is_read_only(
                            dict(getattr(self.tool_registry.get(tool_name), "metadata", {}) or {}),
                            target=tool_name,
                        )
                        else 1,
                        audit_events=audit_events,
                        event_factory=lambda event: emit("tool.retry", event),
                    )
                    result, plugin_events = self.plugin_manager.transform_tool_result(tool_name=tool_name, result=result)
                    for plugin_event in plugin_events:
                        emit("plugin.hook", plugin_event)
                    try:
                        for plugin_event in await self.plugin_manager.post_tool_call(
                            tool_name=tool_name,
                            arguments=arguments,
                            result=result,
                            session_id=sid,
                            run_id=run_id,
                        ):
                            emit("plugin.hook", plugin_event)
                    except Exception as exc:
                        emit("plugin.hook_failed", {"hook": "post_tool_call", "tool": tool_name, "error": str(exc)})
                    if result.get("error_code") == "APPROVAL_REQUIRED":
                        approval_id = dict(dict(result.get("data") or {}).get("approval") or {}).get("approval_id")
                        emit(
                            "approval.pending",
                            {
                                "tool": tool_name,
                                "tool_call_id": tool_call_record["id"],
                                "approval": dict(result.get("data") or {}).get("approval"),
                            },
                        )
                    else:
                        approval_id = None
                    if tool_name == "agent_clarify" and dict(result.get("data") or {}).get("requires_user_input"):
                        emit(
                            "clarify.pending",
                            {
                                "tool": tool_name,
                                "tool_call_id": tool_call_record["id"],
                                "question": dict(result.get("data") or {}).get("question"),
                                "options": dict(result.get("data") or {}).get("options") or [],
                            },
                        )
                    if tool_name == "agent_delegate_task" and result.get("success"):
                        emit("subagent.spawned", dict(result.get("data") or {}))
                    if tool_name in {"agent_cronjob", "agent_job_run"}:
                        emit("cron.triggered", {"tool": tool_name, "success": bool(result.get("success"))})
                    if tool_name == "agent_webhook":
                        emit("webhook.triggered", {"success": bool(result.get("success"))})
                    guardrail_decision = tool_guardrails.observe(tool_name, arguments, result)
                    if guardrail_decision is not None:
                        result = attach_guardrail_metadata(result, guardrail_decision)
                        emit(
                            "tool.guardrail_halt" if guardrail_decision.action == "halt" else "tool.guardrail_warning",
                            {
                                "tool": tool_name,
                                "tool_call_id": tool_call_record["id"],
                                **guardrail_decision.to_metadata(),
                            },
                        )
                    tool_call_record["result"] = result
                    all_tool_calls.append(tool_call_record)
                    result_data = dict(result.get("data") or {}) if isinstance(result.get("data"), dict) else {}
                    intent_id = result_data.get("intent_id") or dict(result_data.get("intent") or {}).get("intent_id")
                    self.session_store.finish_tool_invocation(
                        tool_call_record["id"],
                        status="succeeded" if result.get("success") else "failed",
                        result=result,
                        error_code=result.get("error_code"),
                        error_summary=result.get("error"),
                        duration_ms=int((time.perf_counter() - tool_started) * 1000),
                        approval_id=approval_id,
                        action_intent_id=intent_id,
                    )
                    try:
                        evidence = extract_tool_evidence(
                            self.session_store,
                            user_id=user_id,
                            session_id=sid,
                            run_id=run_id,
                            trace_id=trace_id,
                            tool_call_id=tool_call_record["id"],
                            tool_name=tool_name,
                            arguments=arguments,
                            result=result,
                        )
                        if evidence.get("sources"):
                            tool_call_record["sources"] = [
                                {
                                    "source_id": item.get("source_id"),
                                    "source_type": item.get("source_type"),
                                    "title": item.get("title"),
                                    "url": item.get("url"),
                                    "provider": item.get("provider"),
                                }
                                for item in evidence.get("sources", [])
                            ]
                        if evidence.get("artifacts"):
                            tool_call_record["artifacts"] = [
                                {
                                    "artifact_id": item.get("artifact_id"),
                                    "kind": item.get("kind"),
                                    "title": item.get("title"),
                                    "path": item.get("path"),
                                    "status": item.get("status"),
                                }
                                for item in evidence.get("artifacts", [])
                            ]
                        for source in evidence.get("sources", []):
                            emit(
                                "source.linked",
                                {
                                    "tool": tool_name,
                                    "tool_call_id": tool_call_record["id"],
                                    "source_id": source.get("source_id"),
                                    "source_type": source.get("source_type"),
                                    "provider": source.get("provider"),
                                    "title": source.get("title"),
                                    "url": source.get("url"),
                                    "published_at": source.get("published_at"),
                                    "data_timestamp": source.get("data_timestamp"),
                                },
                            )
                            if source.get("source_type") == "news":
                                emit(
                                    "news.source_linked",
                                    {
                                        "tool": tool_name,
                                        "tool_call_id": tool_call_record["id"],
                                        "source_id": source.get("source_id"),
                                        "title": source.get("title"),
                                        "url": source.get("url"),
                                        "provider": source.get("provider"),
                                        "published_at": source.get("published_at"),
                                    },
                                )
                        for artifact in evidence.get("artifacts", []):
                            emit(
                                "artifact.created",
                                {
                                    "tool": tool_name,
                                    "tool_call_id": tool_call_record["id"],
                                    "artifact_id": artifact.get("artifact_id"),
                                    "kind": artifact.get("kind"),
                                    "title": artifact.get("title"),
                                    "path": artifact.get("path"),
                                    "status": artifact.get("status"),
                                },
                            )
                            if artifact.get("kind") == "quote_snapshot":
                                emit(
                                    "market.quote_snapshot",
                                    {
                                        "tool": tool_name,
                                        "tool_call_id": tool_call_record["id"],
                                        "artifact_id": artifact.get("artifact_id"),
                                        "title": artifact.get("title"),
                                        "preview": artifact.get("preview_json"),
                                    },
                                )
                            if artifact.get("kind") == "terminal_output":
                                emit(
                                    "terminal.output_artifact",
                                    {
                                        "tool": tool_name,
                                        "tool_call_id": tool_call_record["id"],
                                        "artifact_id": artifact.get("artifact_id"),
                                        "title": artifact.get("title"),
                                    },
                                )
                    except Exception as exc:
                        emit(
                            "evidence.extract_failed",
                            {
                                "tool": tool_name,
                                "tool_call_id": tool_call_record["id"],
                                "error": str(exc),
                            },
                        )
                    emit(
                        "tool.completed" if result.get("success") else "tool.failed",
                        {
                            "tool": tool_name,
                            "tool_call_id": tool_call_record["id"],
                            "success": bool(result.get("success")),
                            "latency_ms": int((time.perf_counter() - tool_started) * 1000),
                            "error_code": result.get("error_code"),
                        },
                    )
                    tool_message = {
                        "role": "tool",
                        "tool_call_id": tool_call_record["id"],
                        "name": tool_name,
                        "content": dumps_json(result, ensure_ascii=False, sort_keys=True),
                    }
                    working_messages.append(tool_message)
                    self.session_store.append_message(sid, tool_message)
                    if guardrail_decision is not None and guardrail_decision.action == "halt":
                        guardrail_halt = guardrail_decision.to_metadata()
                        status = "guardrail_halted"
                        final_content = guardrail_decision.message
                        break
                if guardrail_halt is not None:
                    break
            else:
                status = "max_iterations_reached"
                final_content = final_content or "Agent stopped after reaching max_iterations."
                emit("run.max_iterations_reached", {"max_iterations": self.max_iterations})
        except Exception as exc:
            status = "failed"
            failure = redact_audit_text(exc)
            final_content = f"Agent run failed: {failure}"

        if status != "failed" and not final_content:
            if all_tool_calls:
                names = ", ".join(item.get("name", "unknown_tool") for item in all_tool_calls)
                final_content = f"工具调用完成: {names}"
                emit("response.fallback", {"reason": "empty_model_after_tool_calls", "tool_call_count": len(all_tool_calls)})
            else:
                final_content = "AIASK model returned an empty response."
                emit("response.fallback", {"reason": "empty_model_response"})

        try:
            for plugin_event in await self.plugin_manager.on_session_end(session_id=sid, run_id=run_id, status=status):
                emit("plugin.hook", plugin_event)
        except Exception as exc:
            emit("plugin.hook_failed", {"hook": "on_session_end", "error": str(exc)})
        if self._run_cancel_requested(run_id):
            status = "cancelled"
        run_result.content = final_content
        run_result.status = status
        run_result.subruns = list(self.subruns)
        try:
            from ..learning_loop import LearningLoop

            learning_events = LearningLoop(session_store=self.session_store, state_path=self.session_store.path).observe_run(run_result)
            for learning_event in learning_events:
                emit("learning.observed", learning_event)
        except Exception as exc:
            emit("learning.failed", {"error": str(exc)})

        try:
            for plugin_event in await self.plugin_manager.on_session_finalize(
                session_id=sid,
                run_id=run_id,
                status=status,
                response={**run_result.to_dict(), **metadata},
            ):
                emit("plugin.hook", plugin_event)
        except Exception as exc:
            emit("plugin.hook_failed", {"hook": "on_session_finalize", "error": str(exc)})

        return failure
