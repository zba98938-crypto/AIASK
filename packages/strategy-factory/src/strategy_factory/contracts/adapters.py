"""Capabilities used together by the factory scheduler."""
from __future__ import annotations

from dataclasses import dataclass

from .factory import (
    AutonomyGateway,
    FactorResearchGateway,
    IncubationGateway,
    RiskGateway,
    StrategyFactoryRepository,
    ValidationGateway,
    VectorSearchGateway,
)


@dataclass(frozen=True)
class RuntimeAdapters:
    """Typed bundle of host-provided runtime adapters."""

    repository: StrategyFactoryRepository
    vector_search: VectorSearchGateway
    autonomy: AutonomyGateway
    factor_research: FactorResearchGateway
    incubation: IncubationGateway
    validation: ValidationGateway
    risk: RiskGateway
