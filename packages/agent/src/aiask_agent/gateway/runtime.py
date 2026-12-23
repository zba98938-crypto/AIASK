from __future__ import annotations

import json
import logging
import os
from typing import Any

from aiask_quant_core.runtime_paths import project_path

from ..paths import aiask_agent_home
from ..sessions.store import now_iso
from .models import _safe_json
from .router import DeliveryRouter
from .stores import (
    GatewayChannelDirectoryStore,
    GatewayConfigStore,
    GatewayMessageStore,
)

logger = logging.getLogger(__name__)

class GatewayRuntime:
    def __init__(self, *, config: GatewayConfigStore | None = None, messages: GatewayMessageStore | None = None, directory: GatewayChannelDirectoryStore | None = None) -> None:
        self.config = config or GatewayConfigStore()
        self.messages = messages or GatewayMessageStore()
        self.directory = directory or GatewayChannelDirectoryStore(self.messages.path)
        self.router = DeliveryRouter(config=self.config, messages=self.messages, directory=self.directory)
        self.lock_path = aiask_agent_home() / "gateway-runtime.lock"
        self.status_path = aiask_agent_home() / "gateway-runtime.json"

    def status(self) -> dict[str, Any]:
        payload = self.config.status()
        payload["runtime"] = self.runtime_status()
        payload["directory"] = {"count": len(self.directory.list(limit=1000))}
        return payload

    def list_platforms(self) -> list[dict[str, Any]]:
        return self.config.platforms()

    def runtime_status(self) -> dict[str, Any]:
        lock = _safe_json(self.lock_path.read_text(encoding="utf-8") if self.lock_path.exists() else "", {}) if self.lock_path.exists() else {}
        status = _safe_json(self.status_path.read_text(encoding="utf-8") if self.status_path.exists() else "", {}) if self.status_path.exists() else {}
        return {
            "lock_path": str(self.lock_path),
            "status_path": str(self.status_path),
            "locked": self.lock_path.exists(),
            "lock": lock,
            "status": status,
        }

    def write_runtime_status(self, *, state: str, error: str | None = None) -> dict[str, Any]:
        payload = {"state": state, "pid": os.getpid(), "updated_at": now_iso(), "error": error}
        status_path = project_path(self.status_path, name="Gateway runtime status")
        lock_path = project_path(self.lock_path, name="Gateway runtime lock")
        status_path.parent.mkdir(parents=True, exist_ok=True)
        status_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        if state in {"running", "starting"}:
            lock_path.write_text(json.dumps({"pid": os.getpid(), "created_at": now_iso()}, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        elif state in {"stopped", "failed"} and self.lock_path.exists():
            try:
                self.lock_path.unlink()
            except OSError as _swallowed:
                logger.warning("packages/agent/src/aiask_agent/gateway/runtime.py:76: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
                pass
        return payload
