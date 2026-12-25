"""Read previously persisted workflow artifacts."""
from __future__ import annotations

import time
from typing import Any

from ...services.artifact_registry import get_artifact_async
from ..manager_protocol import fail_with_meta, ok_with_meta


async def ai_workflow_artifact(artifact_id: str) -> dict[str, Any]:
    """Inspect a persisted AI workflow artifact by artifact_id."""
    started_at = time.perf_counter()
    artifact = await get_artifact_async(artifact_id)
    if artifact is None:
        return fail_with_meta(
            f"artifact not found: {artifact_id}",
            tool_name="ai_workflow_artifact",
            action="get",
            started_at=started_at,
            source_chain=["services.artifact_registry"],
            error_code="NOT_FOUND",
            extra_meta={
                "quality": {"status": "not_found"},
                "side_effect": {"level": "read_only", "target": artifact_id, "confirmation_required": False},
                "lineage": {"artifact_id": artifact_id},
                "degraded": True,
            },
        )
    return ok_with_meta(
        {"artifact": artifact},
        tool_name="ai_workflow_artifact",
        action="get",
        started_at=started_at,
        source_chain=["services.artifact_registry"],
        extra_meta={
            "quality": {"status": "available"},
            "side_effect": {"level": "read_only", "target": artifact_id, "confirmation_required": False},
            "lineage": {"artifact_id": artifact_id},
            "degraded": False,
        },
    )
