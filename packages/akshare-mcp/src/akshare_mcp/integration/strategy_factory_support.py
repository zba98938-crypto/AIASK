"""Stable host entry points for Strategy Factory incubation support."""
from __future__ import annotations

from collections.abc import Callable
from datetime import time
from typing import Any

from strategy_factory.api.incubation import IncubationRuntimeSupport, resolve_incubation_support


def IncubationFactoryRunnerAdapter(runner: Any) -> IncubationRuntimeSupport:
    """Compatibility constructor for callers that still supply an older runner."""
    return resolve_incubation_support(runner)


def build_incubation_support(
    *,
    run_time: time | None = None,
    dry_run: bool = False,
    auto_apply_review: bool = True,
    owns_paper_trading: bool | None = None,
    db_provider: Callable[[], Any] | None = None,
    **_options: Any,
) -> IncubationRuntimeSupport:
    """Build the provider directly. No runner or second orchestration layer is needed."""
    from ..adapters.incubation import AKShareIncubationProvider

    return AKShareIncubationProvider(
        run_time=run_time,
        dry_run=bool(dry_run),
        auto_apply_review=bool(auto_apply_review),
        owns_paper_trading=owns_paper_trading,
        db_provider=db_provider,
    )


__all__ = ["IncubationFactoryRunnerAdapter", "build_incubation_support"]
