from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import time
import tomllib
from pathlib import Path
from typing import Any
from uuid import uuid4

from aiask_quant_core.runtime_paths import project_path

from ..control_context import control_context_active
from ..intents import ActionIntentStore, public_intent
from ..numeric import bounded_int
from ..paths import aiask_agent_home
from ..tools.policy import ToolPolicy, build_policy_from_env


logger = logging.getLogger(__name__)


def _envelope(
    success: bool,
    *,
    data: Any = None,
    error: str | None = None,
    tool_name: str,
    level: str,
    target: str | None = None,
    idempotent: bool = True,
) -> dict[str, Any]:
    return {
        "success": bool(success),
        "data": data,
        "error": error,
        "meta": {
            "trace_id": f"aiask-agent:{tool_name}:{int(time.time() * 1000)}:{uuid4().hex[:8]}",
            "source_chain": ["aiask_agent.general_tools"],
            "side_effect": {
                "level": level,
                "target": target or tool_name,
                "confirmation_required": False,
                "idempotent": idempotent,
            },
        },
    }


class WorkspaceGuard:
    def __init__(self, policy: ToolPolicy | None = None) -> None:
        self.policy = policy or build_policy_from_env()
        self.roots = tuple(Path(root).expanduser().resolve() for root in self.policy.workspace_roots)

    def resolve(self, raw: str | None, *, must_exist: bool = False) -> Path:
        token = str(raw or ".").strip() or "."
        path = Path(token).expanduser()
        if not path.is_absolute():
            path = self.roots[0] / path
        resolved = path.resolve()
        if must_exist and not resolved.exists():
            raise FileNotFoundError(str(resolved))
        if not self._is_allowed(resolved):
            allowed = ", ".join(str(root) for root in self.roots)
            raise PermissionError(f"path is outside allowed AIASK Agent workspace roots: {resolved}; roots={allowed}")
        return resolved

    def _is_allowed(self, path: Path) -> bool:
        for root in self.roots:
            try:
                path.relative_to(root)
                return True
            except ValueError as _swallowed:
                logger.warning("packages/agent/src/aiask_agent/general_tools.py:80: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                continue
        return False


def _limit_bytes(value: bytes, limit: int) -> tuple[str, bool]:
    limited = bounded_int(limit, default=65536, minimum=1, maximum=1024 * 1024)
    truncated = len(value) > limited
    return value[:limited].decode("utf-8", errors="replace"), truncated


def _is_binary(raw: bytes) -> bool:
    if not raw:
        return False
    sample = raw[:4096]
    return b"\x00" in sample


def _truthy_env(name: str) -> bool:
    return str(os.getenv(name, "")).strip().lower() in {"1", "true", "yes", "on"}


def _sanitized_env() -> dict[str, str]:
    blocked = ("KEY", "TOKEN", "SECRET", "PASSWORD", "COOKIE", "AUTH", "CREDENTIAL")
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if any(token in upper for token in blocked):
            continue
        env[key] = value
    return env


def _sha256_file(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mutation_verification(path: Path, guard: WorkspaceGuard, *, operation: str, before_sha256: str | None = None) -> dict[str, Any]:
    exists = path.exists()
    stat = path.stat() if exists else None
    after_sha256 = _sha256_file(path)
    return {
        "operation": operation,
        "path": str(path),
        "exists": exists,
        "is_file": bool(path.is_file()) if exists else False,
        "allowed_workspace": guard._is_allowed(path.resolve()),
        "size_bytes": stat.st_size if stat else None,
        "mtime": stat.st_mtime if stat else None,
        "sha256": after_sha256,
        "before_sha256": before_sha256,
        "changed": before_sha256 != after_sha256,
    }


def _checkpoint_public(metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "checkpoint_id": metadata.get("checkpoint_id"),
        "path": metadata.get("path"),
        "reason": metadata.get("reason"),
        "created_at": metadata.get("created_at"),
        "existed": bool(metadata.get("existed")),
        "size_bytes": metadata.get("size_bytes"),
        "sha256": metadata.get("sha256"),
    }


def _checkpoint_root(state_path: Path | None) -> Path:
    base = Path(state_path).expanduser().parent if state_path is not None else aiask_agent_home()
    return project_path(base / "file_checkpoints", name="File checkpoints")


def _create_file_checkpoint(path: Path, guard: WorkspaceGuard, checkpoint_dir: Path, *, reason: str) -> dict[str, Any]:
    resolved = path.resolve()
    if not guard._is_allowed(resolved):
        raise PermissionError(f"path is outside allowed AIASK Agent workspace roots: {resolved}")
    if resolved.exists() and not resolved.is_file():
        raise IsADirectoryError(str(resolved))
    checkpoint_dir = project_path(checkpoint_dir, name="File checkpoints")
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    checkpoint_id = f"fchk_{uuid4().hex}"
    backup_path: Path | None = None
    stat = resolved.stat() if resolved.exists() else None
    if resolved.exists():
        backup_path = project_path(checkpoint_dir / f"{checkpoint_id}.blob", name="File checkpoint")
        backup_path.write_bytes(resolved.read_bytes())
    metadata = {
        "checkpoint_id": checkpoint_id,
        "path": str(resolved),
        "reason": str(reason or "manual").strip()[:500] or "manual",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "created_at_epoch": time.time(),
        "existed": bool(resolved.exists()),
        "size_bytes": stat.st_size if stat else 0,
        "sha256": _sha256_file(resolved),
        "backup_path": str(backup_path) if backup_path else None,
    }
    metadata_path = project_path(checkpoint_dir / f"{checkpoint_id}.json", name="Checkpoint metadata")
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return metadata


def _load_checkpoint_metadata(checkpoint_dir: Path, *, checkpoint_id: str | None = None, path: Path | None = None) -> dict[str, Any]:
    checkpoint_dir = project_path(checkpoint_dir, name="File checkpoints")
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    target_path = str(path.resolve()) if path is not None else None
    for metadata_path in checkpoint_dir.glob("fchk_*.json"):
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except Exception as _swallowed:
            logger.warning("packages/agent/src/aiask_agent/general_tools.py:193: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            continue
        if checkpoint_id and metadata.get("checkpoint_id") != checkpoint_id:
            continue
        if target_path and metadata.get("path") != target_path:
            continue
        metadata["_metadata_path"] = str(metadata_path)
        records.append(metadata)
    if not records:
        if checkpoint_id:
            raise FileNotFoundError(f"checkpoint not found: {checkpoint_id}")
        raise FileNotFoundError(f"checkpoint not found for path: {target_path}")
    records.sort(key=lambda item: float(item.get("created_at_epoch") or 0), reverse=True)
    return records[0]


def _python_diagnostics(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() != ".py" or not path.exists() or not path.is_file():
        return []
    import py_compile

    try:
        py_compile.compile(str(path), doraise=True)
        return [{"path": str(path), "language": "python", "status": "passed", "source": "py_compile"}]
    except py_compile.PyCompileError as exc:
        error = exc.exc_value
        return [
            {
                "path": str(path),
                "language": "python",
                "status": "failed",
                "source": "py_compile",
                "message": str(error),
                "line": getattr(error, "lineno", None),
                "offset": getattr(error, "offset", None),
            }
        ]
    except Exception as exc:
        return [{"path": str(path), "language": "python", "status": "failed", "source": "py_compile", "message": str(exc)}]


def _json_diagnostics(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() != ".json" or not path.exists() or not path.is_file():
        return []
    try:
        json.loads(path.read_text(encoding="utf-8"))
        return [{"path": str(path), "language": "json", "status": "passed", "source": "json"}]
    except json.JSONDecodeError as exc:
        return [
            {
                "path": str(path),
                "language": "json",
                "status": "failed",
                "source": "json",
                "message": exc.msg,
                "line": exc.lineno,
                "offset": exc.colno,
            }
        ]


def _toml_diagnostics(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() != ".toml" or not path.exists() or not path.is_file():
        return []
    try:
        tomllib.loads(path.read_text(encoding="utf-8"))
        return [{"path": str(path), "language": "toml", "status": "passed", "source": "tomllib"}]
    except tomllib.TOMLDecodeError as exc:
        return [{"path": str(path), "language": "toml", "status": "failed", "source": "tomllib", "message": str(exc)}]


def _yaml_diagnostics(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() not in {".yaml", ".yml"} or not path.exists() or not path.is_file():
        return []
    try:
        import yaml  # type: ignore[import-not-found]
    except Exception:
        return [
            {
                "path": str(path),
                "language": "yaml",
                "status": "skipped",
                "source": "pyyaml",
                "message": "PyYAML not installed; YAML diagnostics skipped (best-effort).",
            }
        ]
    try:
        yaml.safe_load(path.read_text(encoding="utf-8"))
        return [{"path": str(path), "language": "yaml", "status": "passed", "source": "pyyaml"}]
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        return [
            {
                "path": str(path),
                "language": "yaml",
                "status": "failed",
                "source": "pyyaml",
                "message": str(getattr(exc, "problem", exc)),
                "line": (mark.line + 1) if mark is not None else None,
                "offset": (mark.column + 1) if mark is not None else None,
            }
        ]


def _write_diagnostics(path: Path) -> list[dict[str, Any]]:
    return [*_python_diagnostics(path), *_json_diagnostics(path), *_toml_diagnostics(path), *_yaml_diagnostics(path)]


def build_workspace_handlers(
    *,
    guard: WorkspaceGuard,
    state_path: Path | None,
    intents: ActionIntentStore,
) -> dict[str, Any]:
    checkpoint_dir = _checkpoint_root(state_path)

    def _file_action_intent_required(
        *,
        tool_name: str,
        action: str,
        arguments: dict[str, Any],
        target: str,
        rationale: str,
    ) -> dict[str, Any]:
        params = {
            key: value
            for key, value in dict(arguments or {}).items()
            if not str(key).startswith("_aiask_")
        }
        params["_state_path"] = str(state_path) if state_path is not None else ""
        params["_workspace_roots"] = [str(root) for root in guard.roots]
        params["_created_by_agent_file_tool"] = tool_name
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
            error="filesystem mutation requires ActionIntent confirmation",
            tool_name=tool_name,
            level="filesystem_write",
            target=target,
            idempotent=False,
        )
        payload["error_code"] = "ACTION_INTENT_REQUIRED"
        payload["meta"]["side_effect"]["confirmation_required"] = True
        payload["meta"]["action_intent_required"] = True
        return payload

    async def file_read(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_file_read"
        try:
            path = guard.resolve(arguments.get("path"), must_exist=True)
            if not path.is_file():
                raise IsADirectoryError(str(path))
            raw = path.read_bytes()
            if _is_binary(raw):
                raise ValueError("binary file reads are blocked by AIASK file safety")
            content, truncated = _limit_bytes(raw, bounded_int(arguments.get("max_bytes"), default=262144, minimum=1, maximum=1024 * 1024))
            return _envelope(
                True,
                data={"path": str(path), "content": content, "bytes": len(raw), "truncated": truncated},
                tool_name=tool,
                level="read_only",
                target=str(path),
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def file_write(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_file_write"
        try:
            path = guard.resolve(arguments.get("path"))
            if not control_context_active():
                return _file_action_intent_required(
                    tool_name=tool,
                    action="file.write",
                    arguments=arguments,
                    target=str(path),
                    rationale="Workspace file writes require ActionIntent confirmation.",
                )
            before_sha256 = _sha256_file(path)
            checkpoint = None
            if bool(arguments.get("checkpoint", True)):
                checkpoint = _create_file_checkpoint(path, guard, checkpoint_dir, reason=str(arguments.get("checkpoint_reason") or "pre-write"))
            if bool(arguments.get("create_parent_dirs", False)):
                path.parent.mkdir(parents=True, exist_ok=True)
            content = str(arguments.get("content") or "")
            path.write_text(content, encoding="utf-8")
            return _envelope(
                True,
                data={
                    "path": str(path),
                    "bytes": len(content.encode("utf-8")),
                    "checkpoint": _checkpoint_public(checkpoint) if checkpoint else None,
                    "mutation_verification": _mutation_verification(path, guard, operation="write", before_sha256=before_sha256),
                    "diagnostics": _write_diagnostics(path),
                },
                tool_name=tool,
                level="filesystem_write",
                target=str(path),
                idempotent=False,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="filesystem_write", idempotent=False)

    async def file_list(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_file_list"
        try:
            root = guard.resolve(arguments.get("path"), must_exist=True)
            limit = bounded_int(arguments.get("limit"), default=200, minimum=1, maximum=1000)
            iterator = root.rglob("*") if bool(arguments.get("recursive", False)) else root.iterdir()
            items: list[dict[str, Any]] = []
            for item in iterator:
                if not guard._is_allowed(item.resolve()):
                    continue
                items.append(
                    {
                        "path": str(item),
                        "name": item.name,
                        "type": "directory" if item.is_dir() else "file",
                        "bytes": item.stat().st_size if item.is_file() else None,
                    }
                )
                if len(items) >= limit:
                    break
            return _envelope(True, data={"path": str(root), "items": items}, tool_name=tool, level="read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def file_search(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_file_search"
        try:
            root = guard.resolve(arguments.get("path"), must_exist=True)
            query = str(arguments.get("query") or "")
            if not query:
                raise ValueError("query is required")
            limit = bounded_int(arguments.get("limit"), default=50, minimum=1, maximum=200)
            files = [root] if root.is_file() else list(root.rglob("*"))
            matches: list[dict[str, Any]] = []
            for file_path in files:
                if len(matches) >= limit:
                    break
                if not file_path.is_file() or not guard._is_allowed(file_path.resolve()):
                    continue
                try:
                    for lineno, line in enumerate(file_path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                        if query.lower() in line.lower():
                            matches.append({"path": str(file_path), "line": lineno, "text": line[:500]})
                            if len(matches) >= limit:
                                break
                except Exception as _swallowed:
                    logger.warning("packages/agent/src/aiask_agent/general_tools.py:630: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                    continue
            return _envelope(True, data={"query": query, "matches": matches}, tool_name=tool, level="read_only")
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def file_patch(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_file_patch"
        try:
            path = guard.resolve(arguments.get("path"), must_exist=True)
            if not control_context_active():
                return _file_action_intent_required(
                    tool_name=tool,
                    action="file.patch",
                    arguments=arguments,
                    target=str(path),
                    rationale="Workspace file patches require ActionIntent confirmation.",
                )
            before_sha256 = _sha256_file(path)
            checkpoint = None
            if bool(arguments.get("checkpoint", True)):
                checkpoint = _create_file_checkpoint(path, guard, checkpoint_dir, reason=str(arguments.get("checkpoint_reason") or "pre-patch"))
            old = str(arguments.get("old") or "")
            new = str(arguments.get("new") or "")
            if not old:
                raise ValueError("old text is required")
            count = bounded_int(arguments.get("count"), default=1, minimum=1)
            text = path.read_text(encoding="utf-8")
            if old not in text:
                candidates = difflib.get_close_matches(old, text.splitlines(), n=1, cutoff=0.75)
                if not candidates:
                    raise ValueError("old text was not found")
                old = candidates[0]
            updated = text.replace(old, new, count)
            path.write_text(updated, encoding="utf-8")
            return _envelope(
                True,
                data={
                    "path": str(path),
                    "replacements": min(count, text.count(old)),
                    "checkpoint": _checkpoint_public(checkpoint) if checkpoint else None,
                    "mutation_verification": _mutation_verification(path, guard, operation="patch", before_sha256=before_sha256),
                    "diagnostics": _write_diagnostics(path),
                },
                tool_name=tool,
                level="filesystem_write",
                target=str(path),
                idempotent=False,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="filesystem_write", idempotent=False)

    async def file_mutation_verify(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_file_mutation_verify"
        try:
            path = guard.resolve(arguments.get("path"), must_exist=False)
            operation = str(arguments.get("operation") or "verify").strip().lower() or "verify"
            before_sha256 = str(arguments.get("before_sha256") or "").strip() or None
            data = _mutation_verification(path, guard, operation=operation, before_sha256=before_sha256)
            if bool(arguments.get("include_diagnostics", True)):
                data["diagnostics"] = _write_diagnostics(path)
            return _envelope(True, data=data, tool_name=tool, level="read_only", target=str(path))
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="read_only")

    async def file_checkpoint(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_file_checkpoint"
        try:
            path = guard.resolve(arguments.get("path"), must_exist=False)
            if not control_context_active():
                return _file_action_intent_required(
                    tool_name=tool,
                    action="file.checkpoint",
                    arguments=arguments,
                    target=str(path),
                    rationale="Workspace file checkpoints require ActionIntent confirmation.",
                )
            checkpoint = _create_file_checkpoint(path, guard, checkpoint_dir, reason=str(arguments.get("reason") or "manual"))
            return _envelope(
                True,
                data={"checkpoint": _checkpoint_public(checkpoint)},
                tool_name=tool,
                level="filesystem_write",
                target=str(path),
                idempotent=False,
            )
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="filesystem_write", idempotent=False)

    async def file_rollback(arguments: dict[str, Any]) -> dict[str, Any]:
        tool = "agent_file_rollback"
        try:
            checkpoint_id = str(arguments.get("checkpoint_id") or "").strip() or None
            path_arg = str(arguments.get("path") or "").strip()
            if not checkpoint_id and not path_arg:
                raise ValueError("checkpoint_id or path is required")
            path = guard.resolve(path_arg, must_exist=False) if path_arg else None
            target_preview = str(path) if path is not None else str(checkpoint_id or "file_checkpoint")
            if not control_context_active():
                return _file_action_intent_required(
                    tool_name=tool,
                    action="file.rollback",
                    arguments=arguments,
                    target=target_preview,
                    rationale="Workspace file rollbacks require ActionIntent confirmation.",
                )
            checkpoint = _load_checkpoint_metadata(checkpoint_dir, checkpoint_id=checkpoint_id, path=path)
            target = guard.resolve(str(checkpoint.get("path") or ""), must_exist=False)
            before_sha256 = _sha256_file(target)
            pre_rollback = _create_file_checkpoint(
                target,
                guard,
                checkpoint_dir,
                reason=str(arguments.get("reason") or f"pre-rollback:{checkpoint.get('checkpoint_id')}"),
            )
            if checkpoint.get("existed"):
                backup_raw = str(checkpoint.get("backup_path") or "").strip()
                if not backup_raw:
                    raise FileNotFoundError("checkpoint backup is missing")
                backup_path = Path(backup_raw).resolve()
                backup_path.relative_to(checkpoint_dir.resolve())
                if not backup_path.exists() or not backup_path.is_file():
                    raise FileNotFoundError(f"checkpoint backup not found: {checkpoint.get('checkpoint_id')}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(backup_path.read_bytes())
            else:
                if target.exists():
                    if not target.is_file():
                        raise IsADirectoryError(str(target))
                    target.unlink()
            data = {
                "rolled_back_to": _checkpoint_public(checkpoint),
                "pre_rollback_checkpoint": _checkpoint_public(pre_rollback),
                "mutation_verification": _mutation_verification(target, guard, operation="rollback", before_sha256=before_sha256),
                "diagnostics": _write_diagnostics(target),
            }
            return _envelope(True, data=data, tool_name=tool, level="filesystem_write", target=str(target), idempotent=False)
        except Exception as exc:
            return _envelope(False, error=str(exc), tool_name=tool, level="filesystem_write", idempotent=False)

    return {
        "agent_file_read": file_read,
        "agent_file_write": file_write,
        "agent_file_list": file_list,
        "agent_file_search": file_search,
        "agent_file_patch": file_patch,
        "agent_file_mutation_verify": file_mutation_verify,
        "agent_file_checkpoint": file_checkpoint,
        "agent_file_rollback": file_rollback,
    }
