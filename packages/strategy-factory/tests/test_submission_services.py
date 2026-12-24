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


@pytest.mark.asyncio
@pytest.mark.parametrize("hard_reason", ["temporal_coherence_audit_failed", "broker_write", "lookahead"])
async def test_structural_rejection_cannot_consume_the_only_diagnostic_slot_or_enqueue(monkeypatch, hard_reason):
    from unittest.mock import AsyncMock

    from _admission_helpers import _runtime_ready_candidate
    from strategy_factory.application.submission.diagnostics import DiagnosticAdmission
    from strategy_factory.application.submission.lifecycle_actions import (
        ObservationActions,
    )
    from strategy_factory.application.submitter import StrategySubmitter
    from strategy_factory.contracts.submission import SubmissionExecutionOptions

    monkeypatch.setenv("STRATEGY_FACTORY_DIAGNOSTIC_OBSERVATION_ENABLED", "1")
    monkeypatch.setenv("STRATEGY_FACTORY_DIAGNOSTIC_OBSERVATION_BATCH_LIMIT", "1")
    monkeypatch.setenv("STRATEGY_FACTORY_DIAGNOSTIC_OBSERVATION_TTL_DAYS", "8")
    monkeypatch.setenv("STRATEGY_FACTORY_DIAGNOSTIC_OBSERVATION_HEALTH_GUARD_ENABLED", "1")
    monkeypatch.setenv("STRATEGY_FACTORY_OBSERVE_FIRST_ENABLED", "0")
    monkeypatch.setenv("STRATEGY_FACTORY_WIDE_INTAKE_OBSERVE_ENABLED", "0")
    db = SimpleNamespace(
        get_incubation_factory_health=AsyncMock(return_value={"healthy": True}),
        update_strategy_status=AsyncMock(),
    )
    forbidden = AsyncMock(return_value={})
    monkeypatch.setattr(ObservationActions, "enqueue_diagnostic_observation", forbidden)
    monkeypatch.setattr(ObservationActions, "enqueue_paper_observation", forbidden)
    subject = StrategySubmitter()
    diagnostic = DiagnosticAdmission()
    coordinator = subject._coordinator(db, persistence=subject.persistence)
    candidate = _runtime_ready_candidate(
        "hard",
        name="hard",
        backtest_metrics={"trade_count": 4, "max_drawdown": 0.12},
        dedup_result={"duplicate": False},
        backtest_outcome={"passed": True, "reason_code": "passed"},
    )
    options = SubmissionExecutionOptions()
    context = await coordinator.identity.prepare(candidate, {}, db, options=options)
    gate = {"passed": False, "reason_codes": [hard_reason, "weak_wf_ic_ir"]}
    monkeypatch.setattr(subject.quality, "assess", AsyncMock(return_value=(gate, {}, {})))
    decision = await subject.quality.resolve(context, db, diagnostic)
    await subject.lifecycle.handle_new_candidate(
        strategy_id=context.strategy_id,
        name=context.name,
        candidate=decision.candidate,
        data=decision.data,
        gate=gate,
        quality_report=decision.quality_report,
        backtest_metrics=context.metrics,
        snapshot={},
        validation_report={},
        risk_report={},
        db=db,
        submission_lane=decision.lane,
        submission_action=decision.action,
        options=options,
    )
    assert decision.lane == decision.final_status == "rejected"
    assert decision.action["admission_decision"] == "reject"
    assert hard_reason in decision.action["pre_observe_hard_reject_reasons"]
    db.get_incubation_factory_health.assert_not_awaited()
    forbidden.assert_not_awaited()

    soft_gate = {"passed": False, "reason_codes": ["weak_wf_ic_ir"]}
    monkeypatch.setattr(subject.quality, "assess", AsyncMock(return_value=(soft_gate, {}, {})))
    allowed = await subject.quality.resolve(context, db, diagnostic)
    assert allowed.lane == "diagnostic_observation"
    assert (
        allowed.action["admission_decision"]
        == allowed.action["submission_action"]["admission_decision"]
        == "diagnostic"
    )
    assert allowed.action["planned_submission_lane"] == "formal_incubation"
    assert allowed.action["planned_final_status"] == "incubating"
    assert allowed.candidate["params"]["diagnostic_ttl_days"] == 8
    assert allowed.action["diagnostic_guard"]["allowed"]
    assert allowed.action["diagnostic_fingerprint"]
    db.get_incubation_factory_health.assert_awaited_once()
    assert not await diagnostic.claim(fingerprint="extra")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "failed",
        "unconfirmed",
        "unsupported",
        "persisted",
        "read_only",
        "negative_ack",
        "error",
        "no_id",
        "zero_id",
    ],
)
async def test_record_only_reports_evidence_outcome_separately_from_qualification(monkeypatch, mode):
    from unittest.mock import AsyncMock

    from _admission_helpers import _runtime_ready_candidate
    from strategy_factory.application.submitter import StrategySubmitter

    monkeypatch.setenv("STRATEGY_FACTORY_GATE3_RECORD_ONLY_ENABLED", "1")
    monkeypatch.setenv("STRATEGY_FACTORY_MIN_VALIDATION_GRADE", "S")
    writer = AsyncMock(return_value={"id": 123} if mode == "persisted" else None)
    status = {"negative_ack": "failed", "error": "failed", "no_id": "unconfirmed", "zero_id": "persisted"}.get(
        mode, mode
    )
    if mode == "negative_ack":
        writer.return_value = {"ok": False, "id": 111}
    if mode == "error":
        writer.return_value = {"error": "rejected"}
    if mode == "no_id":
        writer.return_value = {"detail": "unspecified"}
    if mode == "zero_id":
        writer.return_value = {"id": 0}
    if mode == "failed":
        writer.side_effect = OSError("unavailable")
    db = SimpleNamespace()
    if mode != "unsupported":
        db.save_factory_task_evidence = writer
    subject = StrategySubmitter()
    gate = {"passed": True, "validation_grade": "S", "effective_validation_grade": "S"}
    monkeypatch.setattr(subject.quality, "assess", AsyncMock(return_value=(gate, {}, {})))
    result = await subject.submit([_runtime_ready_candidate("audit")], {}, db, read_only=mode == "read_only")
    (record,) = result["strategies"]
    assert record["gate3_audit_evidence_status"] == status
    assert record["gate3_audit_evidence_persisted"] is (status == "persisted")
    assert result["gate3_record_quality_qualified_count"] == int(mode != "read_only")
    assert result["gate3_audit_failed_count"] == 0
    for report in (result, result["gate_report"]["gate_3"], result["gate_report"]["final_decision"]):
        assert report["gate3_audit_evidence_counts"] == {status: 1}
    if mode == "failed":
        assert record["gate3_audit_evidence_error_type"] == "OSError"
    if mode in {"read_only", "unsupported"}:
        writer.assert_not_awaited()
    else:
        writer.assert_awaited_once()
