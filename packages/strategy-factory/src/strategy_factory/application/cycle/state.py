"""Data shared only within one invocation of a factory run context."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..cycle_runner import FactoryRunContext


@dataclass(slots=True)
class CycleState:
    context: FactoryRunContext
    results: dict[str, Any]
    persistence_failures: list[dict[str, Any]] = field(default_factory=list)
    snapshot: dict[str, Any] = field(default_factory=dict)
    read_options: dict[str, bool] = field(default_factory=dict)
