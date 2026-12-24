from __future__ import annotations

import os
import shlex
import sys
import tempfile

from aiask_quant_core.runtime_paths import runtime_temp_dir
from pathlib import Path
from typing import Any

from ..approvals import ApprovalStore, command_requires_approval, public_approval
from ..control_context import control_context_active
from ..intents import ActionIntentStore, public_intent
from ..numeric import bounded_float, bounded_int
from ..plugin_runtime import NativePluginManager
from ..process_registry import ProcessRegistry
from ..terminal_backends import TerminalBackendError, TerminalBackendManager, TerminalInvocation, backend_status, command_targets_aiask_runtime

from .workspace import WorkspaceGuard, _envelope, _sanitized_env


def build_terminal_handlers(
    *,
    guard: WorkspaceGuard,
    state_path: Path | None,
    intents: ActionIntentStore,
) -> dict[str, Any]:
    processes = ProcessRegistry(state_path)
    approvals = ApprovalStore(state_path)
    session_cwds: dict[str, str] = {}
    processes.recover_running(allowed_roots=guard.roots)
    terminal_manager = TerminalBackendManager(processes, allowed_roots=guard.roots)
    plugin_manager = NativePluginManager()

    def _runtime_process_scope_error(
        arguments: dict[str, Any],
        *,
        tool_name: str,
        action: str,
    ) -> dict[str, Any] | None:
        runtime_context = dict(arguments.get("_aiask_runtime_context") or {})
        runtime_session_id = str(runtime_context.get("session_id") or "").strip()
        if not runtime_session_id:
            return None
        requested_session_id = str(arguments.get("session_id") or "").strip()
        if action == "list":
            if requested_session_id and requested_session_id != runtime_session_id:
                payload = _envelope(
                    False,
                    error="process tool cannot target a different session than the active runtime",
                    tool_name=tool_name,
                    level="process_control",
                    target=requested_session_id,
                    idempotent=False,
                )
                payload["error_code"] = "PROCESS_SESSION_SCOPE_VIOLATION"
                payload["meta"]["process_session_guard"] = {
                    "blocked": True,
                    "reason": "runtime_context_scope_mismatch",
                }
                return payload
            arguments["session_id"] = runtime_session_id
            return None
        process_id = str(arguments.get("process_id") or "").strip()
        if not process_id:
            return None
        item = processes.get(process_id)
        if item is None:
            return None
        target_session_id = str(item.get("session_id") or "").strip()
        if target_session_id != runtime_session_id:
            payload = _envelope(
                False,
                error="process tool cannot access a process from a different session than the active runtime",
                tool_name=tool_name,
                level="process_control",
                target=process_id,
                idempotent=False,
            )
            payload["error_code"] = "PROCESS_SESSION_SCOPE_VIOLATION"
            payload["meta"]["process_session_guard"] = {
                "blocked": True,
                "reason": "runtime_context_process_session_mismatch",
            }
            return payload
        return None

    def _runtime_terminal_session(
        arguments: dict[str, Any],
        *,
        tool_name: str,
    ) -> tuple[str, dict[str, Any] | None]:
        runtime_context = dict(arguments.get("_aiask_runtime_context") or {})
        runtime_session_id = str(runtime_context.get("session_id") or "").strip()
        requested_session_id = str(arguments.get("session_id") or "").strip()
        if runtime_session_id and requested_session_id and requested_session_id != runtime_session_id:
            payload = _envelope(
                False,
                error="terminal tool cannot target a different session than the active runtime",
                tool_name=tool_name,
                level="process_execution",
                target=requested_session_id,
                idempotent=False,
            )
            payload["error_code"] = "TERMINAL_SESSION_SCOPE_VIOLATION"
            payload["meta"]["process_session_guard"] = {
                "blocked": True,
                "reason": "runtime_context_scope_mismatch",
            }
            return requested_session_id, payload
        return requested_session_id or runtime_session_id, None

    def _execution_action_intent_required(
        *,
        tool_name: str,
        action: str,
        arguments: dict[str, Any],
        target: str,
        level: str,
        created_by_key: str,
        rationale: str,
        error: str,
    ) -> dict[str, Any]:
        params = {
            key: value
            for key, value in dict(arguments or {}).items()
            if not str(key).startswith("_aiask_") and key != "approval_id"
        }
        params["_state_path"] = str(state_path) if state_path is not None else ""
        params["_workspace_roots"] = [str(root) for root in guard.roots]
        params[created_by_key] = tool_name
        intent = intents.create(
            action=action,
            params=params,
            user_id=arguments.get("user_id"),
            rationale=str(arguments.get("rationale") or rationale),
            ttl_seconds=bounded_int(arguments.get("ttl_seconds"), default=86400, minimum=60, maximum=604800),
        )
        intent_id = str(intent.get("intent_id") or "")
        payload = _envelope(
            False,
            data={
                "required_tool": "agent_action_intent_get",
                "required_confirmation_endpoint": f"/intents/{intent_id}/confirm",
                "intent": public_intent(intent),
                "action_intent_required": True,
                "executed": False,
            },
            error=error,
            tool_name=tool_name,
            level=level,
            target=target,
            idempotent=False,
        )
        payload["error_code"] = "ACTION_INTENT_REQUIRED"
        payload["meta"]["side_effect"]["confirmation_required"] = True
        payload["meta"]["action_intent_required"] = True
        return payload

    async def terminal(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_terminal"
        try:
            command = str(arguments.get("command") or "").strip()
            if not command:
                raise ValueError("command is required")
            session_id, scope_error = _runtime_terminal_session(arguments, tool_name=tool)
            if scope_error is not None:
                return scope_error
            backend = str(arguments.get("backend") or "local").strip().lower() or "local"
            cwd_raw = arguments.get("cwd")
            if cwd_raw is None and session_id and session_id in session_cwds:
                cwd_raw = session_cwds[session_id]
            if backend in {"local", "docker", "singularity"}:
                cwd = guard.resolve(cwd_raw or ".", must_exist=True)
                cwd_value = str(cwd)
            else:
                cwd_value = str(cwd_raw or ".")
            if not control_context_active():
                intent_arguments = {**arguments, "cwd": cwd_value, "backend": backend}
                if session_id:
                    intent_arguments["session_id"] = session_id
                return _execution_action_intent_required(
                    tool_name=tool,
                    action="terminal.run",
                    arguments=intent_arguments,
                    target=cwd_value,
                    level="process_execution",
                    created_by_key="_created_by_agent_terminal_tool",
                    rationale="Terminal command execution requires ActionIntent confirmation.",
                    error="terminal command execution requires ActionIntent confirmation",
                )
            approval_id = str(arguments.get("approval_id") or "").strip()
            if command_targets_aiask_runtime(command) or command_requires_approval(command):
                approval = approvals.get(approval_id) if approval_id else None
                if not approval or approval.get("status") != "approved":
                    reason = "command targets the AIASK server or gateway runtime" if command_targets_aiask_runtime(command) else "dangerous command requires control-plane approval"
                    pending = approvals.create(
                        tool_name=tool,
                        action="terminal",
                        arguments={"command": command, "cwd": arguments.get("cwd") or "."},
                        reason=reason,
                    )
                    payload = _envelope(
                        False,
                        data={"approval": public_approval(pending)},
                        error="approval required",
                        tool_name=tool,
                        level="process_execution",
                        idempotent=False,
                    )
                    payload["error_code"] = "APPROVAL_REQUIRED"
                    return payload
            if command.lower().startswith("aiask-allow "):
                command = command[len("aiask-allow ") :].strip()
            backend_status(backend)
            if session_id:
                session_cwds[session_id] = cwd_value
            timeout = bounded_float(arguments.get("timeout_seconds"), default=30.0, minimum=1.0, maximum=300.0)
            max_output = bounded_int(arguments.get("max_output_bytes"), default=65536, minimum=1, maximum=1024 * 1024)
            env = _sanitized_env()
            for key in list(arguments.get("env_allowlist") or []):
                key = str(key or "").strip()
                if key and key in os.environ:
                    env[key] = os.environ[key]
            data = await terminal_manager.execute(
                TerminalInvocation(
                    command=command,
                    cwd=cwd_value,
                    backend=backend,
                    session_id=session_id or None,
                    stdin=arguments.get("stdin"),
                    background=bool(arguments.get("background", False)),
                    pty=bool(arguments.get("pty", False)),
                    image=arguments.get("image"),
                    resource_limits=dict(arguments.get("resource_limits") or {}),
                    timeout_seconds=timeout,
                    max_output_bytes=max_output,
                    env=env,
                    notify_on_complete=bool(arguments.get("notify_on_complete", False)),
                )
            )
            data, plugin_events = await plugin_manager.transform_terminal_output(command=command, output=data)
            if plugin_events:
                data["plugin_events"] = plugin_events
            return _envelope(
                True,
                data=data,
                tool_name=tool,
                level="process_execution",
                target=cwd_value,
                idempotent=False,
            )
        except TerminalBackendError as exc:
            payload = _envelope(
                False,
                data={"backend": exc.status.to_dict() if exc.status else None},
                error=str(exc),
                tool_name=tool,
                level="process_execution",
                idempotent=False,
            )
            payload["error_code"] = exc.code
            return payload
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="process_execution", idempotent=False)

    async def process(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_process"
        action = str(arguments.get("action") or "list").strip().lower()
        try:
            scope_error = _runtime_process_scope_error(arguments, tool_name=tool, action=action)
            if scope_error is not None:
                return scope_error
            if action == "list":
                data = {
                    "items": processes.list(
                        session_id=arguments.get("session_id"),
                        limit=bounded_int(arguments.get("limit"), default=100, minimum=1, maximum=1000),
                    )
                }
            elif action == "read":
                process_id = str(arguments.get("process_id") or "").strip()
                data = processes.read_output(
                    process_id,
                    max_bytes=bounded_int(arguments.get("max_output_bytes"), default=65536, minimum=1, maximum=1024 * 1024),
                    tail=bool(arguments.get("tail", True)),
                )
            elif action == "kill":
                if not control_context_active():
                    return _execution_action_intent_required(
                        tool_name=tool,
                        action="process.kill",
                        arguments=arguments,
                        target=str(arguments.get("process_id") or "process"),
                        level="process_control",
                        created_by_key="_created_by_agent_process_tool",
                        rationale="Process termination requires ActionIntent confirmation.",
                        error="process termination requires ActionIntent confirmation",
                    )
                data = await terminal_manager.process_action(arguments)
            elif action == "wait":
                if not control_context_active():
                    return _execution_action_intent_required(
                        tool_name=tool,
                        action="process.wait",
                        arguments=arguments,
                        target=str(arguments.get("process_id") or "process"),
                        level="process_control",
                        created_by_key="_created_by_agent_process_tool",
                        rationale="Process wait control requires ActionIntent confirmation.",
                        error="process wait control requires ActionIntent confirmation",
                    )
                data = await terminal_manager.process_action(arguments)
            elif action == "watch":
                if not control_context_active():
                    return _execution_action_intent_required(
                        tool_name=tool,
                        action="process.watch",
                        arguments=arguments,
                        target=str(arguments.get("process_id") or "process"),
                        level="process_control",
                        created_by_key="_created_by_agent_process_tool",
                        rationale="Process watch control requires ActionIntent confirmation.",
                        error="process watch control requires ActionIntent confirmation",
                    )
                data = await terminal_manager.process_action(arguments)
            else:
                raise ValueError(f"unsupported process action: {action}")
            return _envelope(True, data=data, tool_name=tool, level="process_control", idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="process_control", idempotent=False)

    async def execute_python(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_execute_python"
        code = str(arguments.get("code") or "")
        if not code:
            return _envelope(False, error="code is required", tool_name=tool, level="code_execution", idempotent=False)
        cwd = guard.resolve(arguments.get("cwd") or str(guard.roots[0]), must_exist=True)
        if not control_context_active():
            return _execution_action_intent_required(
                tool_name=tool,
                action="code.execute_python",
                arguments={**arguments, "cwd": str(cwd)},
                target=str(cwd),
                level="code_execution",
                created_by_key="_created_by_agent_code_tool",
                rationale="Python code execution requires ActionIntent confirmation.",
                error="python code execution requires ActionIntent confirmation",
            )
        with tempfile.TemporaryDirectory(dir=runtime_temp_dir(), prefix="aiask_agent_code_") as tmp:
            script = Path(tmp) / "snippet.py"
            script.write_text(code, encoding="utf-8")
            next_args = dict(arguments)
            next_args["command"] = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
            next_args["cwd"] = str(cwd)
            result = await terminal(next_args)
            result["meta"]["source_chain"].append("aiask_agent.general_tools.execute_python")
            result["meta"]["side_effect"]["level"] = "code_execution"
            return result

    return {
        "agent_terminal": terminal,
        "agent_process": process,
        "agent_execute_python": execute_python,
    }
