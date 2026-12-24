"""Result and source information shared by research consumers."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ResearchResult:
    data: dict[str, Any] | None
    source_chain: list[str] = field(default_factory=list)
    error: str | None = None

    @classmethod
    def failure(cls, error: str, *, data: dict | None = None, source_chain: list[str] | None = None):
        return cls(data, source_chain or [], error=str(error))

    def report(self) -> dict:
        """Scheduler reports retain failure details and partial validation results."""
        response = {"success": self.error is None, "data": self.data, "source_chain": list(self.source_chain)}
        if self.error is not None:
            response["error"] = self.error
        return response

    def require_data(self) -> dict:
        if self.error is not None:
            raise RuntimeError(self.error)
        return self.data or {}


def _payload_from_artifact_row(artifact: dict | None) -> dict:
    if not isinstance(artifact, dict):
        return {}
    payload = artifact.get("payload") if isinstance(artifact.get("payload"), dict) else artifact
    return payload if isinstance(payload, dict) else {}
