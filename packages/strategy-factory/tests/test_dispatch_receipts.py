"""Dispatch work needs admission and a confirmed transition to running."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from strategy_factory.application.factory_execution import FactoryExecutionMode
from strategy_factory.application.scheduling.dispatch import DispatchQueue
from strategy_factory.application.scheduling.policy import DispatchLimits


class Store:
    def __init__(self):
        self.row = {}
        self.receipts = {}
        self.updates = []
        self.commit_terminal = False

    def create_strategy_factory_dispatch(self, payload):
        self.row = dict(payload)
        return self.receipts.get("queued", self.row)

    async def update_strategy_factory_dispatch(self, key, **fields):
        assert key == self.row["dispatch_id"]
        status = fields["status"]
        self.updates.append(status)
        if status not in self.receipts or self.commit_terminal and status == "success":
            self.row.update(fields)
        receipt = self.receipts.get(status, self.row)
        if isinstance(receipt, Exception):
            raise receipt
        return receipt

    def get_strategy_factory_dispatch(self, key):
        return dict(self.row)


def queue():
    return DispatchQueue(DispatchLimits(parallel=False, max_concurrency=1), datetime.now)


def enqueue(requests, db, run):
    return requests.enqueue(
        db, mode=FactoryExecutionMode.LEGACY_PRIMARY, engine="v2", target_codes=[], run=run
    )


REJECTED = [None, False, {}, {"ok": False}, {"status": "refused"}, {"dispatch_id": "other", "success": True}]


@pytest.mark.asyncio
@pytest.mark.parametrize("ack", REJECTED)
async def test_rejected_admission_does_not_publish_or_start_work(ack):
    requests, db, run = queue(), Store(), AsyncMock()
    db.receipts["queued"] = ack
    with pytest.raises(RuntimeError, match="create_strategy_factory_dispatch"):
        await enqueue(requests, db, run)
    assert not requests.tasks and not requests.running and requests.latest_id is None
    run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("ack", REJECTED)
async def test_rejected_running_transition_never_executes(ack):
    requests, db, run = queue(), Store(), AsyncMock()
    db.receipts["running"] = ack
    key = (await enqueue(requests, db, run))["dispatch_id"]
    await requests.tasks[key]
    run.assert_not_called()
    row = await requests.get(db, key)
    assert row["status"] == "failed"
    assert "update_strategy_factory_dispatch" in row["error"]
    assert not requests.tasks and not requests.running


@pytest.mark.asyncio
@pytest.mark.parametrize("ack", [True, {"acknowledged": True}])
async def test_boolean_receipt_keeps_the_queued_identity(ack):
    requests, db = queue(), Store()
    db.receipts["queued"] = ack
    run = AsyncMock(return_value={"run_id": "r", "status": "success"})
    queued = await enqueue(requests, db, run)
    assert queued["accepted"] and queued["status"] == "queued"
    await requests.tasks[queued["dispatch_id"]]
    run.assert_awaited_once()
    assert db.row["status"] == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", [False, True])
@pytest.mark.parametrize("ack", [False, None, {"status": "refused"}, OSError("lost acknowledgement")])
async def test_terminal_refusal_needs_matching_readback_even_when_primary_succeeded(commit, ack):
    requests, db = queue(), Store()
    db.receipts["success"] = ack
    db.commit_terminal = commit

    async def run(store, *, dispatch_id, **kwargs):
        primary = requests.primary_run(store, dispatch_id)
        primary.run_id = "r"
        primary.durable_status = "success"
        primary.acknowledged = True
        return {"run_id": "r", "status": "success"}

    key = (await enqueue(requests, db, run))["dispatch_id"]
    await requests.tasks[key]
    row = await requests.get(db, key)
    assert row["status"] == ("success" if commit else "failed")
    assert row["metadata"]["dispatch_write_acknowledged"] is False
    assert row["metadata"]["dispatch_write_error"]
    assert row["metadata"]["durable_run_status"] == "success"
    assert db.updates == (["running", "success"] if commit else ["running", "success", "failed"])
    assert not requests.tasks and not requests.running


@pytest.mark.asyncio
async def test_unconfirmed_failure_remains_diagnosable_without_a_live_task():
    requests, db = queue(), Store()
    db.receipts.update(running=False, failed=None)
    key = (await enqueue(requests, db, AsyncMock()))["dispatch_id"]
    await requests.tasks[key]
    row = await requests.get(db, key)
    assert db.row["status"] == "queued"
    assert row["status"] == "failed"
    assert row["metadata"]["dispatch_write_acknowledged"] is False
    assert row["metadata"]["durable_dispatch_status"] is None
    assert row["metadata"]["dispatch_write_error"]
    assert not requests.tasks and not requests.running
