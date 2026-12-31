"""Run-scoped record of the hypotheses offered to factor screening."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from threading import Lock
from typing import Any


def _get(candidate: Any, field: str, default: Any = None) -> Any:
    if isinstance(candidate, dict):
        return candidate.get(field, default)
    return getattr(candidate, field, default)


def validation_spec(candidate: Any) -> dict[str, Any]:
    if isinstance(candidate, dict):
        return dict(candidate)
    method = getattr(candidate, "to_validation_dict", None)
    if callable(method):
        return method()
    return {
        field: _get(candidate, field)
        for field in ("name", "expression_dsl", "inputs", "expected_holding_period", "direction")
    }


def _digest(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def quick_cache_key(spec: dict[str, Any]) -> str:
    # The complete spec can affect validation eligibility. Cache hits must
    # never mask a change to declared fields, direction or compiler inputs.
    return _digest(spec)


class FactorTrialRegistry:
    """One family per cycle. Worker threads can report screening concurrently."""

    def __init__(self, run_id: str, validation_codes: list[str]) -> None:
        self._run_id = run_id
        self._validation_codes = [str(code) for code in validation_codes]
        self._trials: dict[str, dict[str, Any]] = {}
        self._structural: dict[tuple[str, str], Counter[str]] = {}
        self._lock = Lock()

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._trials)

    def record(self, candidate: Any, event: str, *, reasons=()) -> None:
        spec = validation_spec(candidate)
        expression = str(spec.get("expression_dsl") or "").strip()
        name = str(spec.get("name") or _get(candidate, "name", "") or "")
        engine = str(_get(candidate, "generation_engine") or "unknown")
        hypothesis = {
            "expression_dsl": expression,
            "inputs": sorted({str(field) for field in (spec.get("inputs") or [])}),
            "expected_holding_period": spec.get("expected_holding_period"),
            "direction": spec.get("direction"),
        }
        if not expression:
            hypothesis["unresolved_name"] = name
        key = _digest([self._run_id, hypothesis])
        with self._lock:
            row = self._trials.setdefault(key, {
                "trial_id": key, **hypothesis, "names": set(), "engines": set(),
                "events": Counter(), "reasons": Counter(),
            })
            row["names"].add(name)
            row["engines"].add(engine)
            row["events"][event] += 1
            row["reasons"].update(str(reason) for reason in reasons)

    def record_structure(self, engine: str, expression: str, event: str) -> None:
        """Record proxy scoring attempts before a validation spec is offered."""
        with self._lock:
            counts = self._structural.setdefault((engine, expression.strip()), Counter())
            counts[event] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            trials = [{
                **row, "names": sorted(row["names"]), "engines": sorted(row["engines"]),
                "events": dict(row["events"]), "reasons": dict(row["reasons"]),
            } for _, row in sorted(self._trials.items())]
            structures = [
                {"engine": engine, "expression_dsl": expression, "events": dict(events)}
                for (engine, expression), events in sorted(self._structural.items())
            ]
        event_counts: Counter[str] = Counter()
        for row in trials:
            event_counts.update(row["events"])
        for row in structures:
            event_counts.update(row["events"])
        measured_trial_count = sum(
            bool(row["events"].get("quick_started") or row["events"].get("strict_started"))
            for row in trials
        )
        return {
            "contract_version": "factor_mining.trials.v2",
            "trial_family_id": self._run_id,
            "counting_policy": "unique_registered_formula_specs_before_strict_screen",
            "recorded_trial_count": len(trials),
            "market_trial_started_count": measured_trial_count,
            "structural_expressions": structures,
            "validation_codes": list(self._validation_codes),
            "event_counts": dict(event_counts),
            "trials": trials,
        }
