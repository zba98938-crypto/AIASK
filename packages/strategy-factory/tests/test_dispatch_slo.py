from strategy_factory.application.scheduling.dispatch_results import (
    reconcile_receipts,
    summarize_dispatches,
)


def receipt(key="a", run="one", code="001"):
    return dict(
        dispatch_id=key,
        run_id=run,
        status="success",
        metadata=dict(
            result_status="success",
            product_success=True,
            candidates_spawned=2,
            recorded_candidate_count=2,
            candidate_recording_complete=True,
            formal_incubation_count=2,
            formal_submission_count=2,
            requested_target_codes=[code],
            covered_target_codes=[code],
            missing_target_codes=[],
            coverage_complete=True,
            cycle_stage_statuses={"backtest": "completed", "submit": "completed"},
        ),
    )


def test_replay_missing_then_repaired():
    plan = {"a": ["001"], "b": ["002"]}
    a, b = receipt(), receipt("b", "two", "002")
    partial = reconcile_receipts(plan, [a, a])["dispatch_slo"]
    assert partial["planned"] == 2 and partial["rates"]["formal_submission"] == 0.5
    assert partial["counts"]["missing_receipt"] == 1
    repaired = reconcile_receipts(plan, [b, a, a])
    assert repaired["dispatch_slo"]["rates"]["formal_submission"] == 1
    assert repaired["confirmed_formal_count"] == 4
    assert repaired["dispatch_slo"]["approval"] == "pending_approval"
    assert repaired["dispatch_slo"]["formal_acceptance_rate"] is None


def test_reused_identity_cannot_count_and_conflicts_are_order_independent():
    plan = {"a": ["001"], "b": ["002"]}
    a, b = receipt(), receipt("b", "two", "002")
    collision = receipt("a", "two")
    for rows in ([a, collision, b], [collision, a, b]):
        result = reconcile_receipts(plan, rows)
        assert result["confirmed_formal_count"] == 0
        assert result["conflicting_dispatch_ids"] == ["a", "b"]
        assert result["dispatch_slo"]["counts"]["identity_conflict"] == 2
    report = summarize_dispatches(
        list(plan.values()), [a, receipt("b", "one", "002")], default_universe=False
    )
    assert report["summary"]["dispatch_slo"]["counts"]["formal_submission"] == 0


def test_stop_and_unknown_keep_original_denominator():
    observation = receipt()
    observation["metadata"]["result_status"] = "success_observe_only"
    failed = dict(dispatch_id="c", run_id="three", status="failed")
    summary = summarize_dispatches(
        [["001"], ["003"], ["004"], ["005"]],
        [observation, failed],
        default_universe=False,
        error=TimeoutError(),
    )["summary"]
    metrics = summary["dispatch_slo"]
    for name in ("observe_only", "failed", "unconfirmed", "not_dispatched"):
        assert metrics["rates"][name] == 0.25
    assert metrics["rates"]["formal_submission"] == 0
    empty = summarize_dispatches([], [], default_universe=False)["summary"][
        "dispatch_slo"
    ]
    assert empty["rates"]["technical_success"] is None


def test_readback_controls_shard_rate():
    plan = {"a": ["001"], "b": ["002"]}
    a, b = receipt(), receipt("b", "two", "002")
    a["metadata"]["formal_acceptance_count"] = 2
    for value, expected in [(None, None), (True, None), (3, None), (1, 0.5), (2, 1)]:
        b["metadata"]["formal_acceptance_count"] = value
        metrics = reconcile_receipts(plan, [a, a, b])["dispatch_slo"]
        assert metrics["formal_acceptance_rate"] == expected
        assert metrics["rates"]["formal_submission"] == 1


async def check_binding(tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.api.runtime import register_factory_schema
    from strategy_factory.application.cycle.production import (
        read_admission,
        candidate_receipt,
    )

    register_factory_schema()
    db = SQLiteAdapter(path=tmp_path / "admissions.sqlite3")
    try:
        await db.initialize()
        async with db.acquire() as conn:
            await conn.execute(
                "INSERT INTO strategies (id,name,strategy_type,status) VALUES ('s','sample','buy_and_hold','incubating')"
            )
        await db.save_paper_account(
            dict(id="p", name="sample", initial_capital=100000, current_capital=100000)
        )
        row = dict(
            status="incubating",
            submission_lane="formal_incubation",
            strategy_id="s",
            incubation_account_id="p",
            factory_run_id="r",
            tested_object_hash="h",
            submission_action_completed=True,
            created_strategy_pool=True,
            lifecycle_transition_steps=[
                dict(step="status_transition", status="success"),
                dict(step="ensure_incubation_account", status="success", detail={}),
            ],
        )
        payload = dict(
            unique_candidates=[dict(tested_object_hash="h")],
            submit_result=dict(strategies=[row]),
        )
        for source, expected in [(None, None), ("other", 0), ("r", 1)]:
            if source:
                await db.save_strategy_incubation_account(
                    "s", "p", source_run_id=source
                )
            proof = await read_admission(db, "s", "r", {"account": {"id": "p"}})
            row["lifecycle_transition_steps"][1]["detail"]["admission_readback"] = proof
            summary = candidate_receipt("r", [], payload)
            assert summary["formal_submission_count"] == 1
            assert summary["formal_acceptance_count"] == expected
    finally:
        await db.close()


def test_binding_roundtrip(tmp_path):
    import asyncio

    asyncio.run(check_binding(tmp_path))


def test_late_acceptance_only_fills_missing_evidence():
    from itertools import permutations

    plan = {"dispatch_a_01": ["001"], "dispatch_b_02": ["002"]}
    original = receipt("dispatch_a_01")
    late = receipt("dispatch_a_01")
    late["metadata"]["formal_acceptance_count"] = 2
    other = receipt("dispatch_b_02", "two", "002")
    other["metadata"]["formal_acceptance_count"] = 2
    for batch in permutations([original, late, other]):
        result = reconcile_receipts(plan, [*batch, late])
        assert result["complete"] and result["acceptance_complete"]
        assert result["accepted_by_dispatch"] == {"dispatch_a_01": 2, "dispatch_b_02": 2}
        assert result["dispatch_slo"]["formal_acceptance_rate"] == 1
    pending = reconcile_receipts(plan, [original, other])
    assert pending["complete"] and not pending["acceptance_complete"]
    assert pending["acceptance_gap_dispatch_ids"] == ["dispatch_a_01"]
    assert pending["dispatch_slo"]["formal_acceptance_rate"] is None
    for bad in [0, 1, 3, True, "2"]:
        invalid = receipt("dispatch_a_01")
        invalid["metadata"]["formal_acceptance_count"] = bad
        for batch in permutations([original, late, invalid]):
            conflict = reconcile_receipts(plan, [*batch, other])
            assert conflict["conflicting_dispatch_ids"] == ["dispatch_a_01"]
            assert conflict["accepted_by_dispatch"] == {"dispatch_b_02": 2}
            assert conflict["dispatch_slo"]["formal_acceptance_rate"] is None
