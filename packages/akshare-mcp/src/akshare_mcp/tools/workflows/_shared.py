"""Shared response steps, quality metadata and opt-in workflow persistence."""
from __future__ import annotations

import logging
import math
import time
from typing import Any
from uuid import uuid4

from ...services.artifact_registry import register_artifact_async

logger = logging.getLogger(__name__)


def _response_success(response: Any) -> bool:
    return not isinstance(response, dict) or response.get("success", True) is not False


def _response_data(response: Any) -> dict[str, Any]:
    if not isinstance(response, dict):
        return {}
    data = response.get("data")
    return dict(data) if isinstance(data, dict) else {}


def _safe_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as _swallowed:
        logger.warning("cannot parse numeric workflow input: %s: %s", type(_swallowed).__name__, _swallowed)
        return None
    return parsed if math.isfinite(parsed) else None


def _step(step: str, response: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "step": step,
        "success": _response_success(response),
    }
    if isinstance(response, dict):
        payload["output"] = response
    else:
        payload["output"] = {"value": response}
    return payload


def _collect_failed_steps(steps: list[dict[str, Any]]) -> list[str]:
    return [str(item.get("step") or "") for item in steps if not item.get("success")]


def _meta_quality(
    *,
    workflow_name: str,
    steps: list[dict[str, Any]],
    minimum_quality_passed: bool | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    failed_steps = _collect_failed_steps(steps)
    quality = {
        "status": "good" if not failed_steps else "partial_failed",
        "failed_steps": failed_steps,
        "step_count": len(steps),
        "successful_steps": len(steps) - len(failed_steps),
        "workflow": workflow_name,
    }
    if minimum_quality_passed is not None:
        quality["minimum_quality_passed"] = minimum_quality_passed
    if extra:
        quality.update(extra)
    return quality


async def _persist_optional_artifact(
    *,
    enabled: bool,
    artifact_id: str | None,
    strategy: str,
    payload: dict[str, Any],
) -> str | None:
    if not enabled and not artifact_id:
        return None
    resolved_artifact_id = str(artifact_id or f"{strategy}_{int(time.time())}_{uuid4().hex[:8]}")
    artifact_payload = dict(payload or {})
    artifact_payload["artifact_id"] = resolved_artifact_id
    artifact_payload.setdefault("strategy", strategy)
    artifact_payload.setdefault("strategy_version", "workflow_v1")
    await register_artifact_async(
        artifact_payload
    )
    return resolved_artifact_id
