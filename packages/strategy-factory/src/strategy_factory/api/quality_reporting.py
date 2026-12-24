"""Public quality reporting and panel helpers."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from ..application.quality_reporting import (
    PROVISIONAL_MIN_STATISTICAL_CHECKS_PASSED,
    build_quality_report,
    has_only_statistical_gate_failures,
    is_factory_ai_prototype_strategy,
    maybe_grant_provisional_incubation,
    normalize_quality_gate_result,
    quality_gate_reason_code,
    safe_metric_value,
)

from ..application.report_runners import _run_risk_report, _run_validation_report


if TYPE_CHECKING:
    from ..application.quality_gates import GateResult


_QUALITY_GATE_EXPORTS = {
    "GateResult",
    "build_completed_gate_3_report",
    "build_legacy_gate_report",
    "build_pending_gate_3_report",
    "finalize_gate_report",
    "gate_0_structural",
    "gate_1_fast_screen",
    "run_gated_filter",
    "run_gated_submission_pipeline",
}


def preview_run_correction(
    strategy: dict[str, Any],
    profile: dict[str, Any],
    gate: dict[str, Any],
    *,
    validation_report: dict[str, Any] | None = None,
    backtest_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute the submission correction fields without submitting a candidate."""
    from ..application.submission_gate.correction import _inject_run_correction_metrics

    return _inject_run_correction_metrics(
        strategy, profile, gate, validation_report=validation_report, backtest_metrics=backtest_metrics,
    )


def preview_candidate_admission(gate: dict[str, Any], *, candidate: dict[str, Any]) -> dict[str, Any]:
    """Evaluate the standard draft candidate decision without submitting it."""
    from ..application.submission.plan import AdmissionPlan

    return AdmissionPlan._resolve_submission_action_plan(
        gate,
        candidate=candidate,
        refresh_existing=False,
        existing_status="draft",
        incubation_budget_track="formal_incubation",
    )


def _quality_gate_export(name: str) -> Any:
    module = import_module("..application.quality_gates", __package__)
    return getattr(module, name)


def build_completed_gate_3_report(*args, **kwargs):
    return _quality_gate_export("build_completed_gate_3_report")(*args, **kwargs)


def build_legacy_gate_report(*args, **kwargs):
    return _quality_gate_export("build_legacy_gate_report")(*args, **kwargs)


def build_pending_gate_3_report(*args, **kwargs):
    return _quality_gate_export("build_pending_gate_3_report")(*args, **kwargs)


def finalize_gate_report(*args, **kwargs):
    return _quality_gate_export("finalize_gate_report")(*args, **kwargs)


def gate_0_structural(*args, **kwargs):
    from ..runtime.composition import compatibility_providers
    if "dsl_compiler" not in kwargs:
        kwargs["dsl_compiler"] = compatibility_providers().strategy_dsl_compiler
    return _quality_gate_export("gate_0_structural")(*args, **kwargs)


async def gate_1_fast_screen(*args, **kwargs):
    return await _quality_gate_export("gate_1_fast_screen")(*args, **kwargs)


async def run_gated_filter(*args, **kwargs):
    from ..runtime.composition import compatibility_providers
    if "dsl_compiler" not in kwargs:
        kwargs["dsl_compiler"] = compatibility_providers().strategy_dsl_compiler
    return await _quality_gate_export("run_gated_filter")(*args, **kwargs)


async def run_gated_submission_pipeline(*args, **kwargs):
    from ..runtime.composition import compatibility_providers
    from .runtime_components import StrategySubmitter

    db = args[2] if len(args) > 2 else kwargs.get("db")
    providers = compatibility_providers(db=db)
    kwargs.setdefault("dsl_compiler", providers.strategy_dsl_compiler)
    if kwargs.get("submitter") is None:
        kwargs["submitter"] = StrategySubmitter(providers=providers)
    return await _quality_gate_export("run_gated_submission_pipeline")(*args, **kwargs)


async def _build_strategy_panels(*args, **kwargs):
    from ..application.panels import _build_strategy_panels as target

    return await target(*args, **kwargs)


async def build_strategy_panels(*args, **kwargs):
    return await _build_strategy_panels(*args, **kwargs)


async def run_validation_report(*args, **kwargs):
    return await _run_validation_report(*args, **kwargs)


async def run_risk_report(*args, **kwargs):
    return await _run_risk_report(*args, **kwargs)


__all__ = [
    "preview_candidate_admission",
    "preview_run_correction",
    "GateResult",
    "PROVISIONAL_MIN_STATISTICAL_CHECKS_PASSED",
    "_build_strategy_panels",
    "_run_risk_report",
    "_run_validation_report",
    "build_strategy_panels",
    "build_completed_gate_3_report",
    "build_legacy_gate_report",
    "build_pending_gate_3_report",
    "build_quality_report",
    "finalize_gate_report",
    "gate_0_structural",
    "gate_1_fast_screen",
    "has_only_statistical_gate_failures",
    "is_factory_ai_prototype_strategy",
    "maybe_grant_provisional_incubation",
    "normalize_quality_gate_result",
    "quality_gate_reason_code",
    "run_risk_report",
    "run_gated_filter",
    "run_gated_submission_pipeline",
    "run_validation_report",
    "safe_metric_value",
]


def __getattr__(name: str) -> Any:
    if name in _QUALITY_GATE_EXPORTS:
        value = _quality_gate_export(name)
        globals()[name] = value
        return value
    raise AttributeError(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
