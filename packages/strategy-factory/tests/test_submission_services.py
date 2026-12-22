"""Isolated behavior of the individual submission stages and their composition."""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest


def test_coordinator_owns_only_stage_services():
    from dataclasses import is_dataclass

    from strategy_factory.application.services.lifecycle_coordinator import (
        StrategyLifecycleCoordinator,
    )
    from strategy_factory.application.submission.coordinator import (
        SubmissionCoordinator,
    )
    from strategy_factory.application.submission.persistence import (
        StrategyUpsertService,
    )
    from strategy_factory.contracts.submission import (
        SubmissionContext,
        SubmissionDecision,
        SubmissionOutcome,
    )

    assert all(is_dataclass(t) for t in (SubmissionContext, SubmissionDecision, SubmissionOutcome))
    assert {"identity", "quality", "persistence", "lifecycle", "recording", "reporting", "repository"} <= set(
        inspect.signature(SubmissionCoordinator).parameters
    )
    for service in (SubmissionCoordinator, StrategyLifecycleCoordinator, StrategyUpsertService):
        assert "submitter" not in inspect.signature(service).parameters


@pytest.mark.asyncio
async def test_required_write_isolated_from_optional_writes_and_prediction_failure():
    from strategy_factory.application.submission.persistence import (
        StrategyUpsertService,
    )
    from strategy_factory.infrastructure.factory_repository import (
        FactoryRepository,
        MissingCapability,
    )

    calls = []

    class DB:
        async def save_strategy(self, row):
            calls.append(("row", row["id"]))

        async def save_strategy_trade_prediction(self, payload):
            calls.append(("prediction", payload["prediction_id"]))
            raise OSError("no space")

        async def save_strategy_metrics(self, *_args):
            calls.append(("metric", _args[1]))

    async def update(db, sid, status, **_kwargs):
        calls.append(("status", sid, status))

    persistence = StrategyUpsertService(update_status=update)
    kwargs = dict(
        strategy_id="s1",
        candidate={
            "trade_prediction_contract": {"contract_hash": "hash"},
            "trade_prediction_contract_status": "ready",
        },
        data={"id": "s1"},
        validation_report=None,
        risk_report=None,
        metrics={"trades_count": 0},
        gate={},
        refresh_existing=False,
    )
    await persistence.persist_candidate(repository=FactoryRepository(DB()), read_only=True, **kwargs)
    assert not calls
    with pytest.raises(MissingCapability):
        await persistence.persist_candidate(repository=FactoryRepository(object()), read_only=False, **kwargs)
    assert not calls
    await persistence.persist_candidate(repository=FactoryRepository(DB()), read_only=False, **kwargs)
    assert calls == [
        ("row", "s1"),
        ("prediction", "tp_s1_hash"),
        ("metric", "backtest"),
        ("status", "s1", "submitted"),
    ]
    entries = persistence.drain_failures()
    assert [(e["period"], e["error_type"], e["payload"]["strategy_id"]) for e in entries] == [
        ("trade_prediction", "OSError", "s1")
    ]
    assert persistence.drain_failures() == []


@pytest.mark.asyncio
async def test_metric_retry_is_bounded_and_cancellation_is_not_retried():
    from strategy_factory.application.submission.persistence import (
        StrategyUpsertService,
    )

    attempts = []

    async def save(*_args):
        attempts.append(1)
        raise OSError("unavailable")

    service = StrategyUpsertService()
    assert not await service.save_metric_with_retry(
        SimpleNamespace(save_strategy_metrics=save), "s", "risk", {"var": None}, attempts=3, initial_delay=0
    )
    assert len(attempts) == 3
    (entry,) = service.drain_failures()
    assert (entry["period"], entry["attempts"], entry["payload"]) == ("risk", 3, {"var": None})

    async def cancel(*_args):
        attempts.append(1)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await service.save_metric_with_retry(SimpleNamespace(save_strategy_metrics=cancel), "s", "risk", {})
    assert len(attempts) == 4
    assert not service.drain_failures()


@pytest.mark.asyncio
async def test_diagnostic_budget_is_per_batch_and_parallel_claims_are_atomic(monkeypatch):
    from strategy_factory.application.submission.diagnostics import DiagnosticAdmission

    monkeypatch.setenv("STRATEGY_FACTORY_DIAGNOSTIC_OBSERVATION_ENABLED", "1")
    monkeypatch.setenv("STRATEGY_FACTORY_DIAGNOSTIC_OBSERVATION_BATCH_LIMIT", "2")
    first, second = DiagnosticAdmission(), DiagnosticAdmission()
    committed = await asyncio.gather(*(first.claim(fingerprint=str(i % 5)) for i in range(40)))
    assert sum(committed) == 2
    assert await second.claim(fingerprint="0")
    assert not await second.claim(fingerprint="0")
    assert await second.claim(fingerprint="1")


@pytest.mark.asyncio
async def test_cancelled_batch_recovers_already_failed_writes_without_crossing_batches(monkeypatch):
    from strategy_factory.application.submission.coordinator import (
        SubmissionCoordinator,
    )
    from strategy_factory.application.submitter import StrategySubmitter

    subject = StrategySubmitter()
    blocked = asyncio.Event()

    async def reject(*args):
        raise OSError("no space")

    async def execute(coordinator, candidate, snapshot, *, read_only):
        await coordinator.persistence.save_metric_with_retry(
            coordinator.repository.connection, candidate["id"], "backtest", {"value": 0}, attempts=1
        )
        if candidate["id"] == "interrupted":
            blocked.set()
            await asyncio.Event().wait()
        return None

    monkeypatch.setattr(SubmissionCoordinator, "execute", execute)
    db = SimpleNamespace(save_strategy_metrics=reject)
    pending = asyncio.create_task(subject.submit([{"id": "interrupted"}], {}, db))
    try:
        await asyncio.wait_for(blocked.wait(), 3)
        other = await subject.submit([{"id": "normal"}], {}, db)
        assert [item["strategy_id"] for item in other["persistence_dlq"]] == ["normal"]
        assert subject.drain_persistence_dlq() == []
    finally:
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    recovered = subject.drain_persistence_dlq()
    assert [item["strategy_id"] for item in recovered] == ["interrupted"]
    assert recovered[0]["payload"] == {"value": 0}
    assert subject.drain_persistence_dlq() == []


@pytest.mark.asyncio
async def test_failed_aggregation_recovers_batch_errors_and_reraises(monkeypatch):
    from strategy_factory.application import submitter

    async def reject(*args):
        raise OSError("busy")

    async def fail(coordinator, candidates, snapshot, *, read_only):
        await coordinator.persistence.save_metric_with_retry(
            coordinator.repository.connection, "incomplete", "risk", {"value": None}, attempts=1
        )
        raise ValueError("invalid report")

    monkeypatch.setattr(submitter, "submit_batch", fail)
    subject = submitter.StrategySubmitter()
    with pytest.raises(ValueError, match="invalid report"):
        await subject.submit([], {}, SimpleNamespace(save_strategy_metrics=reject))
    assert [item["strategy_id"] for item in subject.drain_persistence_dlq()] == ["incomplete"]
    assert subject.drain_persistence_dlq() == []
