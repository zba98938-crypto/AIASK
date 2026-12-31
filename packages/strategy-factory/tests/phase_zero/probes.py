"""Explicit gate probes. Failures are logged and owned, never xfailed."""

from datetime import date, datetime, timezone
from pathlib import Path
import runpy
import numpy as np
import pytest
from .fixtures import world

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module", autouse=True)
def _verify_source_paths():
    # This explicit cross-package diagnostic also runs against an exported baseline.
    # Never mix a checkout with an older wheel in the validation environment.
    from importlib.util import find_spec

    packages = ("akshare-mcp", "aiask-quant-core", "strategy-factory")
    with pytest.MonkeyPatch.context() as patch:
        for package in packages:
            source = ROOT / "packages" / package / "src"
            patch.syspath_prepend(str(source))
            spec = find_spec(package.replace("-", "_"))
            if (
                not spec
                or not spec.origin
                or not Path(spec.origin).resolve().is_relative_to(source.resolve())
            ):
                pytest.fail("unexpected source for " + package)
        yield


def test_D01_calendar():
    from strategy_factory.application.oos_freeze import plan_future_window

    with pytest.raises(ValueError, match="minimum_twenty"):
        plan_future_window("2026-10-20T09:00Z", 19)
    assert len(plan_future_window("2026-10-20T09:00Z")["planned_sessions"]) == 20
    try:
        window = plan_future_window("2026-12-28T09:00Z")
    except ValueError as exc:
        assert str(exc) == "holdout_calendar_year_unverified"
        pytest.fail("Missing verified coverage for 2027")
    assert len(window["planned_sessions"]) == 20 and window["calendar"]


def test_D14_frequency():
    from aiask_quant_core._validation_support import deflated_sharpe_ratio

    r = np.tile([-0.0098, 0.0102], 120)
    scores = [
        deflated_sharpe_ratio(r, n_trials=20, periods_per_year=n)["dsr"]
        for n in (1, 252)
    ]
    print(scores)
    assert scores[0] == pytest.approx(scores[1])


def test_D07_repeat():
    from akshare_mcp.services.incubation_factory.forward_verifier import ForwardVerifier

    calc = ForwardVerifier()._compute_skill_lcb
    assert calc([1.0] * 60) <= calc([1.0])


@pytest.mark.parametrize(
    "case",
    [
        "control",
        "missing_snapshot",
        "same_day",
        "expired",
        "invalid_fold",
        "invalid_holdout",
        "short_cost",
        "future_fill",
    ],
)
def test_D02_O04_certificate(case, monkeypatch):
    from strategy_factory.application import tradeability_gate

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 21, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(tradeability_gate, "datetime", Fixed)
    t = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "test_tradeability_gate.py")
    )
    build = t["build_tradeability_certificate"]
    c, bt, p = t["_candidate"](), t["_backtest_evidence"](), t["_paper_evidence"]()
    stamp = "2026-10-20T16:00:00+08:00"
    snap = {"snapshot_hash": "a" * 64, "as_of": stamp}
    base = build(c, data_snapshot=snap, issued_at=stamp)
    for leg in (bt, p):
        leg.update(
            {
                k: base[k]
                for k in (
                    "candidate_id",
                    "strategy_id",
                    "tested_object_hash",
                    "execution_contract_hash",
                    "cost_model_version",
                )
            }
        )
        leg.update(
            snapshot_hash=snap["snapshot_hash"], observed_at=stamp, available_at=stamp
        )
    if case == "missing_snapshot":
        snap = {}
    elif case == "same_day":
        for i, row in enumerate(p["nav_observations"]):
            row["date"] = f"2026-01-05T10:{i:02}:00+08:00"
    elif case == "expired":
        stamp = "2026-01-01T16:00:00+08:00"
        snap["as_of"] = stamp
        for leg in (bt, p):
            leg.update(observed_at=stamp, available_at=stamp)
    elif case == "invalid_fold":
        for i, f in enumerate(bt["oos_folds"]):
            f["trading_dates"] = [f"invalid-{i}-{j}" for j in range(120)]
    elif case == "invalid_holdout":
        bt["final_holdout"]["start"] = "2026-02-31"
    elif case == "short_cost":
        bt["cost_scenarios"]["conservative"]["daily_net_returns"].pop()
    elif case == "future_fill":
        bt["execution"]["order_fill_events"][0].update(
            signal_date="2099-01-01", execution_date="2099-01-02"
        )
    cert = build(
        c, data_snapshot=snap, issued_at=stamp, backtest_evidence=bt, paper_evidence=p
    )
    print(case, cert["status"], cert["reason_codes"])
    if case == "expired":
        assert (
            cert["status"] != "paper_validated"
            or not t["validate_tradeability_certificate_freshness"](
                cert, c, data_snapshot=snap
            )["valid"]
        )
    else:
        assert (cert["status"] == "paper_validated") == (case == "control")


@pytest.mark.parametrize("rolling", [False, True])
def test_O05_rank(rolling):
    from akshare_mcp.services.factor_candidate_compiler import _fn_rank, _fn_ts_rank

    fn = _fn_ts_rank if rolling else _fn_rank
    x = list(range(100, 200))
    old = fn(x).iloc[60:100]
    new = fn(x + list(range(30))).iloc[60:100]
    assert (old != new).sum() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["refusal", "missing", "zero"])
async def test_O19_feedback(case):
    from strategy_factory.application.submission.feedback import FactorFeedback

    class Gateway:
        async def report_factor_performance(self, *args):
            return {"written": case != "refusal"}

    metrics = (
        {
            "turnover_rate": 0,
            "turnover": 0.7,
            "estimated_cost_rate": 0,
            "cost_assumptions": {"commission_rate": 0.3},
        }
        if case == "zero"
        else {}
    )
    r = await FactorFeedback(providers=None, gateway=Gateway()).report(
        candidate={"factor_pool_factor_id": "F"},
        strategy_id="S",
        metrics=metrics,
        validation_report={},
        gate={"passed": True},
        read_only=False,
    )
    if case == "refusal":
        assert not r["reported"]
    elif case == "missing":
        assert r["metrics"]["realized_ic"] is None
    else:
        assert (r["metrics"]["realized_turnover"], r["metrics"]["realized_cost"]) == (
            0,
            0,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["control", "buy", "sell", "interrupted"])
async def test_O11_O12_settle(tmp_path, case):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.infrastructure.factory_schema import register_factory_schema

    t = runpy.run_path(
        str(ROOT / "packages/akshare-mcp/tests/test_paper_fill_execution_price.py")
    )
    register_factory_schema()
    db = SQLiteAdapter(path=tmp_path / "paper.sqlite")
    t["sd"].clear_cache()
    try:
        await db.initialize()
        svc = t["StrategyIncubationService"]()
        strategy, account = await t["_strategy"](db, svc)
        await t["_bars"](
            db, "600000", [("2026-10-20", 10.0, 10.2), ("2026-10-21", 10.4, 10.6)]
        )
        if case == "sell":
            await t["_position"](db, account, code="600000", quantity=100, cost=10.0)
        price = {"sell": 11.0, "buy": world()["orders"][0]["price"]}.get(case, 10.6)
        await t["_order"](
            db,
            account,
            code="600000",
            signal_date="2026-10-20",
            direction="sell" if case == "sell" else "buy",
            price=price,
        )

        async def settle():
            return await svc.settle_orders(db, strategy, date(2026, 10, 21))

        if case == "interrupted":
            async with db.acquire() as conn:
                await conn.execute(
                    "CREATE TRIGGER fail_trade BEFORE INSERT ON paper_trades BEGIN SELECT RAISE(ABORT,'P0_interrupted'); END"
                )
            try:
                await settle()
            except Exception as exc:
                assert "P0_interrupted" in str(exc)
            assert not await t["_trades"](db)
            async with db.acquire() as conn:
                await conn.execute("DROP TRIGGER fail_trade")
        await settle()
        trades = await t["_trades"](db)
        if case in ("buy", "sell"):
            assert not trades
        else:
            assert len(trades) == 1
            async with db.acquire() as conn:
                pos = await conn.fetchrow(
                    "SELECT quantity FROM paper_positions WHERE account_id=$1", account
                )
            assert pos["quantity"] == trades[0]["quantity"] == 100
    finally:
        t["sd"].clear_cache()
        await db.close()


@pytest.mark.parametrize("case", ["empty", "stale", "zero", "control"])
def test_O02_readiness(case):
    from strategy_factory.application.services.readiness_service import ReadinessService

    summary = dict(
        active_factor_count=100,
        active_candidate_count=100,
        governed_candidate_pool_active=True,
        active_family_names=list("abcdef"),
        factor_source_mode="governed_candidate_pool",
        governed_source_candidate_count=100,
    )
    snapshot = {
        "date": "2001-01-01" if case == "stale" else "2026-12-31",
        "as_of": world()["cutoff"],
        "completeness": {"completion_ratio": 0 if case == "zero" else 1.0},
        "sources": {"event_driven": {"status": "success"}},
        "event_driven": {"tasks_ready_count": 3},
    }
    r = ReadinessService().evaluate(
        {} if case == "empty" else snapshot, {"summary": summary}
    )
    print(case, r["can_proceed"], r["blockers"])
    assert r["can_proceed"] == (case == "control")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["on_time", "late", "tomorrow", "scope"])
async def test_O15_O17_events(case):
    from strategy_factory.application.collect import DataCollector
    from strategy_factory.application.opportunity import MarketOpportunityScanner

    t = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "test_event_source_authenticity.py")
    )
    event = t["_verified_event_cluster"]()
    w = world()
    when = {
        "late": w["events"][3]["available"],
        "tomorrow": "2027-01-01T09:00:00+08:00",
    }.get(case, w["events"][0]["available"])
    event["evidence"].update(evidence_time=when, available_at=when)
    event["themes"][0]["target_symbols"] = w["events"][0]["symbols"]
    db = t["_EventDb"](
        clusters=[event],
        signals={
            event["event_id"]: [
                dict(
                    symbol="000001",
                    theme_code="order_contract",
                    direction="positive",
                    final_score=0.92,
                    theme_score=0.92,
                    rationale="official",
                )
            ]
        },
    )
    payload, status, *_ = await DataCollector._collect_event_driven_snapshot(db)
    tasks = MarketOpportunityScanner._build_event_driven_tasks(
        {"date": "2026-12-31", "as_of": w["cutoff"], "event_driven": payload},
        [dict(code="000001", name="Test", industry="bank")],
    )
    print(case, status, [task.get("target_symbols") for task in tasks])
    if case in ("late", "tomorrow"):
        assert not tasks
    elif case == "scope":
        assert tasks[0]["target_symbols"] == ["000001"]
    else:
        assert len(tasks) == 1


@pytest.mark.asyncio
async def test_O16_publisher():
    t = runpy.run_path(
        str(ROOT / "packages/akshare-mcp/tests/test_market_event_sources.py")
    )
    db = t["_PersistBridgeDb"]([])
    for uid in ("A", "B"):
        item = dict(
            title="000001 signs major order contract",
            summary="Official disclosure for a new signed order contract.",
            date="2026-06-06",
            provider="cninfo",
            source_tier="tier_a",
            doc_uid="cninfo:000001:2026-06-06:" + uid,
        )
        await t["persist_normalized_events"](db, "000001", "notice", [item])
    assert db.events[0]["metadata"]["validation_summary"]["cross_source_count"] == 1


@pytest.mark.asyncio
async def test_O13_resume(tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter
    from strategy_factory.infrastructure.factory_schema import register_factory_schema
    from akshare_mcp.services.incubation_factory.horizon_scorer import (
        HorizonScorer,
        score_horizon,
        load_daily_bars,
    )

    t = runpy.run_path(
        str(
            next(
                (ROOT / "packages").glob("*/tests/test_strategy_trade_prediction_p0.py")
            )
        )
    )
    p = runpy.run_path(
        str(ROOT / "packages/akshare-mcp/tests/test_paper_fill_execution_price.py")
    )
    register_factory_schema()
    db = SQLiteAdapter(path=tmp_path / "resume.sqlite")
    try:
        await db.initialize()
        payload = t["_prediction_payload"]()
        payload["contract_json"]["stock_code"] = "600000"
        pred = await db.save_strategy_trade_prediction(payload)
        scorer = HorizonScorer()
        await p["_bars"](db, "600000", [("2026-06-08", 10.0, 10.1)])
        result = await scorer.verify_pending(db, as_of=date(2026, 6, 8))
        print(result)
        assert result["score_status_counts"] == {"pending_market_data": 1}
        await p["_bars"](db, "600000", [("2026-06-09", 10.1, 10.3)])
        end = date(2026, 6, 9)
        bars = await load_daily_bars(db, "600000", before=end)
        direct = score_horizon(pred, bars, as_of=end)
        after = await scorer.verify_pending(db, as_of=end)
        print(direct, after)
        assert direct.status == "ok"
        assert after["score_status_counts"] == {"ok": 1}
    finally:
        await db.close()


def suite(name, package="strategy-factory"):
    return runpy.run_path(
        str(ROOT / "packages" / package / "tests" / f"test_{name}.py")
    )


def test_D03_misaligned_matrix():
    from strategy_factory.application.tradeability_gate import (
        _validate_multiple_testing,
    )

    raw = suite("tradeability_gate")["_backtest_evidence"]()
    daily = [r for fold in raw["oos_folds"] for r in fold["daily_net_returns"]]
    matrix = raw["multiple_testing"]
    assert len(matrix["family_net_returns"]) == len(daily)
    matrix["trading_dates"] = [d for f in raw["oos_folds"] for d in f["trading_dates"]][
        ::-1
    ]
    matrix["family_net_returns"] = matrix["family_net_returns"][::-1]
    assert matrix["family_net_returns"][0][0] != daily[0]
    assert not _validate_multiple_testing(raw, daily)["available"]


def test_D05_capacity():
    from strategy_factory.application.tradeability_gate import (
        _validate_execution_and_cost_evidence,
    )

    t = suite("tradeability_gate")
    raw = t["_backtest_evidence"]()
    raw["liquidity_capacity"] = t["_profile"]()["liquidity_capacity"]
    fill = raw["execution"]["order_fill_events"][0]
    admitted = []
    for qty in (100, 1000, 1000000):
        fill.update(quantity=qty, adv=100000, notional=qty * fill["fill_price"])
        admitted.append(_validate_execution_and_cost_evidence(raw)["available"])
    assert not admitted[-1], admitted


def factor_quality(ic):
    from akshare_mcp.services.factor_mining_factory.quality import (
        evaluate_validation_evidence,
    )

    return evaluate_validation_evidence(
        dict(
            metrics=dict(
                sample_dates=100,
                rank_ic_mean=ic,
                rank_ic_ir=ic * 10,
                positive_ratio=0.3 if ic < 0 else 0.7,
                negative_ratio=0.7 if ic < 0 else 0.3,
            ),
            coverage=dict(avg_cross_section_n=100),
            persisted_outputs=dict(ic_history_rows=100),
            lookahead_audit=dict(risk_level="low"),
        )
    )


def test_D06_factor_admission_is_not_profit():
    result = factor_quality(world()["factors"]["positive"])
    assert result["passed"]
    assert not result["summary"].get("net_contribution")
    assert not result.get("formal_admission")
    assert not factor_quality(0)["passed"]


def source_outage(monkeypatch):
    from akshare_mcp.services import market_event_sources as sources

    monkeypatch.setattr(
        sources,
        "fetch_sse_official_announcements",
        lambda *a, **k: [dict(doc_uid="sse:A", stock_code="600000", provider="sse")],
    )
    monkeypatch.setattr(
        sources, "fetch_cninfo_official_announcements", lambda *a, **k: []
    )
    return sources.fetch_official_market_event_documents(
        "2026-06-01", "2026-06-08", providers=["sse", "szse", "bse"], limit=5
    )


def test_D08_denominator(monkeypatch):
    result = source_outage(monkeypatch)
    status = result["sources"]
    assert set(status) == {"sse", "szse", "bse"}
    assert sum(r["status"] == "ok" for r in status.values()) == 1
    assert len(result["items"]) == 1


def test_D09_event_is_only_research():
    t = suite("event_task_generator")
    event = t["NormalizedEvent"](
        event_id="evt",
        event_name="supply",
        event_type="commodity",
        source="manual",
        confidence=0.95,
        intensity=0.8,
        horizon="swing_5_20d",
        valid_from="2026-05-24T00:00:00+00:00",
        valid_until="2026-06-13T00:00:00+00:00",
    )
    impact = t["ThemeImpact"](
        theme_code="oil",
        direction_sign=1,
        magnitude=0.7,
        confidence=0.85,
        lag_days=1,
        depth=0,
        breadth="narrow",
    )
    task = t["_build_event_task"](
        event, impact, ["600028"], event_source="manual", dedupe_key="evt:oil:600028"
    )
    assert task["event_context"]["confidence"] == 0.85
    assert task["research_task"]["event_window"]["lag_days"] == 1
    for obj in (task, task["event_context"], task["research_task"]):
        assert all(
            obj.get(k) is None
            for k in ("win_probability", "abnormal_return", "net_alpha")
        )


def test_D10_run_chain():
    from strategy_factory.api.factory_runs import FactoryRunContract

    refs = []
    for i, factory in enumerate(
        ("market_event_ingest", "factor_mining", "strategy_factory", "incubation")
    ):
        ref = dict(
            candidate_id="candidate-A", version="v1", parent=f"r{i - 1}" if i else None
        )
        row = FactoryRunContract.from_mapping(
            dict(
                run_id=f"r{i}",
                factory=factory,
                status="partial" if i == 3 else "success",
                evidence_refs=[ref],
            )
        )
        decoded = FactoryRunContract.from_mapping(row.to_dict()).to_dict()
        assert decoded["evidence_refs"] == [ref]
        assert decoded["factory"] == factory
        refs.append(decoded)
    assert refs[-1]["status"] == "partial"
    assert [r["evidence_refs"][0]["parent"] for r in refs[1:]] == [
        r["run_id"] for r in refs[:-1]
    ]


def test_D11_missing_losers():
    from strategy_factory.application.scheduling.feedback import (
        _scheduler_feedback_family_observations,
    )

    batch = dict(
        gate_3_input=3,
        gate_3_failed=2,
        gate_3_passed=1,
        incubation_budget_summary={"family_counts": {"momentum": 3}},
        strategies=[dict(candidate_family="momentum", passed=True, status="submitted")],
    )
    groups, summary = _scheduler_feedback_family_observations({"submit_result": batch})
    assert summary["gate_3_failed"] == 2
    assert sum(g["gate_3_input_count"] for g in groups.values()) == summary[
        "gate_3_input"
    ] or summary.get("incomplete"), groups


@pytest.mark.asyncio
async def test_D12_recover_once(tmp_path):
    from aiask_quant_core.storage.sqlite import SQLiteAdapter

    db = SQLiteAdapter(path=tmp_path / "stale.sqlite3")
    await db.initialize()
    try:
        row = await db.request_factory_run(
            dict(
                factory="strategy_factory",
                idempotency_key="cross-day",
                params={"day": "2025-12-31"},
            )
        )
        key = row["run_id"]
        await db.claim_factory_run(key, owner_id="gone", pid=11)
        async with db.acquire() as con:
            await con.execute(
                "UPDATE factory_run_ledger SET started_at=$2,heartbeat_at=$2 WHERE run_id=$1",
                key,
                "2025-12-31T23:59:59+00:00",
            )
            await con.execute(
                "UPDATE factory_run_locks SET expires_at_epoch=0 WHERE run_id=$1", key
            )
        assert [
            r["run_id"]
            for r in await db.recover_stale_factory_runs(stale_after_seconds=60)
        ] == [key]
        assert not await db.recover_stale_factory_runs(stale_after_seconds=60)
        assert (await db.get_factory_run(key))["status"] == "queued"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_D13_version_drift(tmp_path):
    t = suite("quality_report_provenance")
    db = await t["_adapter"](tmp_path / "versions.sqlite3")
    try:
        await t["_seed_strategy"](db, "v")
        await db.save_strategy_quality_report("v", "submission", {"passed": False})
        current = t["QUALITY_REPORT_MEASUREMENT_CONTRACT"]
        assert (await db.get_strategy_quality_report("v"))[
            "measurement_contract"
        ] == current
        await t["_raw"](
            db,
            "UPDATE strategy_quality_reports SET measurement_contract=$1 WHERE strategy_id=$2",
            "legacy",
            "v",
        )
        assert (await db.get_strategy_quality_report("v"))[
            "measurement_contract"
        ] == "legacy"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_O01_mature_replay(tmp_path, monkeypatch):
    import json

    t = suite("oos_maturity")
    experiment = t["experiment"].__wrapped__(tmp_path, monkeypatch)
    pending = await t["evaluate"](experiment)
    assert pending["status"] == "ready_unmeasured"
    result = await t["evaluate"](experiment, replay=True)
    assert result["status"] == "measured" and not result["quality_admission_granted"]
    data = json.loads(
        (Path(result["evidence_directory"]) / "engine-results.json").read_text()
    )
    assert set(data) == set(experiment[3]["target_codes"])
    assert t["json_digest"](data) == result["engine_results_sha256"]


def test_O03_renamed_candidate():
    from strategy_factory.contracts.candidate_contract import build_tested_object_hash

    base = suite("tradeability_gate")["_candidate"]()
    renamed = dict(base, name="renamed", strategy_id="other", candidate_id="another")
    assert build_tested_object_hash(base) == build_tested_object_hash(renamed)
    assert build_tested_object_hash(base) != build_tested_object_hash(
        dict(base, params={"short_period": 12, "long_period": 30})
    )


def test_O06_signed_formula():
    from akshare_mcp.services.factor_candidate_compiler import (
        compile_factor_candidate,
        evaluate_compiled_factor,
    )
    from aiask_quant_core.backtest.multi_factor_strategy import MultiFactorStrategy

    t = suite("multiple_testing_trial_denominator", "akshare-mcp")
    frames = t["_frames"](n_dates=200, n_codes=2)
    expressions = ("momentum_20d", "-momentum_20d")
    for frame in frames.values():
        scores = []
        signals = []
        for expr in expressions:
            compiled = compile_factor_candidate(t["_candidate"](expr))
            assert compiled["valid"]
            scores.append(evaluate_compiled_factor(compiled, frame).to_numpy())
            strategy = MultiFactorStrategy()
            strategy.set_parameters(
                {"factor_weights": {"value": 1.0}, "factor_dsl": expr}
            )
            signals.append(strategy.generate_signals(frame["close"].to_numpy()))
        np.testing.assert_allclose(scores[0], -scores[1], equal_nan=True)
        assert np.any(signals[0] != signals[1]), (
            "opposite DSL ignored by ordinary multi_factor path"
        )


@pytest.mark.asyncio
async def test_O07_search_budget(monkeypatch):
    from types import SimpleNamespace as NS
    from akshare_mcp.services.factor_mining_factory import factory
    from akshare_mcp.services import factor_validation_pipeline

    observed = []

    async def validate(db, payload, **kw):
        observed.append(kw["recorded_trial_count"])
        return {"success": False}

    monkeypatch.setattr(factory, "_strict_validation_candidate_limit", lambda: 2)
    monkeypatch.setattr(
        factor_validation_pipeline, "validate_factor_candidate_pipeline", validate
    )
    candidates = [
        NS(
            name=str(i),
            quick_evidence={"quality_score": i},
            to_validation_dict=lambda i=i: {"name": str(i)},
        )
        for i in range(5)
    ]
    obj = factory.FactorMiningFactory()
    await obj._validate_batch(None, candidates, NS(validation_codes=["600000"]))
    assert len(observed) == 2
    assert observed == [5, 5], observed


def test_O08_inverse_pool():
    from strategy_factory.application.research.factor_research_builder import (
        FactorResearchBuilder as B,
    )

    ic = world()["factors"]["negative"]
    quality = factor_quality(ic)
    assert quality["passed"]
    record = dict(
        factor_id="inverse",
        name="inverse",
        family="momentum",
        status="active",
        expression_dsl="rank(open)",
        admission_grade="A",
        current_ic=ic,
        direction=-1,
        validation_summary=dict(
            quality["summary"], quality_status="promoted", direction=-1
        ),
    )
    assert B._is_eligible_active_pool_factor(dict(record, current_ic=-ic, direction=1))
    assert B._is_eligible_active_pool_factor(record), (
        "inverse factor excluded before ranking"
    )


@pytest.mark.asyncio
async def test_O09_write_refusal(monkeypatch):
    from akshare_mcp.services.factor_mining_factory.factory import FactorMiningFactory
    from akshare_mcp.services.factor_mining_factory.pool import storage

    calls = []

    async def refuse(db, record):
        calls.append(record["factor_id"])
        return {"saved": False, "error": "fixture refusal"}

    monkeypatch.setattr(storage, "save_factor_to_pool", refuse)
    batch = [
        dict(
            admitted=True,
            record={"factor_id": "new"},
            retired_records=[{"factor_id": "old"}],
        )
    ]
    try:
        receipt = await FactorMiningFactory()._persist_admitted_factors(None, batch)
    except (RuntimeError, OSError):
        receipt = {"saved": False}
    assert calls == ["new"] and (
        not batch
        or not batch[0]["admitted"]
        or receipt
        and receipt.get("saved") is False
    ), (calls, batch, receipt)


@pytest.mark.asyncio
async def test_O10_proxy_after_read_failure(monkeypatch):
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock
    from akshare_mcp.services import signal_tracker, incubation

    obj = signal_tracker.SignalTracker()
    bars = [{"date": f"2026-01-{i:02d}", "close": 10 + i / 10} for i in range(1, 31)]
    obj._get_klines_with_fallback = AsyncMock(return_value=bars)
    db = NS(
        get_signals=AsyncMock(side_effect=OSError("unavailable")),
        save_signals=AsyncMock(return_value=1),
    )
    sink = NS(sync_signals_to_orders=AsyncMock(return_value={"created_count": 0}))
    monkeypatch.setattr(incubation, "get_strategy_incubation_service", lambda: sink)
    await obj._generate_signals(
        db, {"id": "s", "target_symbols": ["600000"]}, as_of=date(2026, 1, 30)
    )
    assert db.get_signals.await_count
    assert not db.save_signals.await_count, db.save_signals.await_args


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["listed", "deprecated"])
async def test_O14_destination(target, monkeypatch):
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock
    from akshare_mcp.services import incubation_pipeline, promotion_pipeline

    obj = incubation_pipeline.StrategyIncubationPipelineService()
    obj._derive_snapshot = AsyncMock(
        return_value={"pipeline_stage": "graduation_ready", "strategy_id": "s"}
    )
    obj._apply_account_state = AsyncMock()
    obj._record_domain_event = AsyncMock()
    review = NS(review=AsyncMock(return_value={"applied_transition": {"to": target}}))
    monkeypatch.setattr(
        promotion_pipeline, "get_strategy_promotion_pipeline_service", lambda: review
    )
    saved = []

    async def save(row):
        saved.append(dict(row))
        return row

    result = await obj.run_strategy(
        NS(save_strategy_incubation_pipeline_snapshot=save),
        {"id": "s"},
        auto_apply_review=True,
        task_run_id=1,
    )
    assert review.review.await_count == 1
    assert (
        result["auto_promoted"]
        == bool(saved[-1].get("auto_promoted"))
        == (target == "listed")
    )


def test_O18_degraded_summary(monkeypatch):
    from strategy_factory.cli.run_market_event_ingest import _compact_round_summary

    status = source_outage(monkeypatch)["sources"]
    assert status["szse"]["status"] != "ok"
    summary = _compact_round_summary(
        {"status": "partial", "event_source_status": status, "errors": []}
    )
    assert summary["error_count"] or summary.get("status") == "partial", summary


@pytest.mark.asyncio
async def test_O20_observe_shards():
    from strategy_factory.cli.run_strategy_factory import StrategyFactoryRunner

    class Scheduler:
        async def dispatch_run(self, db, *, execution_mode, target_codes):
            return {
                "status": "success_observe_only",
                "target_codes": target_codes,
                "submitted": 0,
            }

    codes = [f"{i:06}" for i in range(1, 82)]
    result = await StrategyFactoryRunner(
        target_codes=codes, dispatch_run=True
    )._execute_dispatch_run_batch(Scheduler(), {})
    assert [c for r in result["dispatches"] for c in r["target_codes"]] == codes, (
        result["summary"]
    )
    assert result["status"] != "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_id", ["old", "new"])
async def test_O09_atomic_rotation(tmp_path, failed_id):
    from types import SimpleNamespace
    from contextlib import closing
    import sqlite3
    from akshare_mcp.services.factor_mining_factory.factory import FactorMiningFactory
    from akshare_mcp.services.factor_mining_factory.pool import storage

    path = tmp_path / "rotate.sqlite3"
    old = dict(
        factor_id="old",
        name="old",
        family="momentum",
        status="active",
        expression_dsl="rank(close)",
        admission_date="2026-01-01",
    )
    new = dict(old, factor_id="new", name="new")
    with closing(sqlite3.connect(path)) as conn:
        db = SimpleNamespace(conn=conn)
        assert await storage.ensure_factor_pool_tables(db)
        assert (await storage.save_factor_to_pool(db, old))["saved"]
        conn.execute(f"""CREATE TRIGGER refuse BEFORE INSERT ON factor_pool_active
            WHEN NEW.factor_id='{failed_id}' BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
        conn.commit()
        try:
            await FactorMiningFactory()._persist_admitted_factors(
                db,
                [
                    dict(
                        admitted=True,
                        record=new,
                        retired_records=[dict(old, status="retired")],
                    )
                ],
            )
        except (RuntimeError, sqlite3.Error):
            pass
    with closing(sqlite3.connect(path)) as con:
        inventory = con.execute(
            "SELECT factor_id,status FROM factor_pool_active ORDER BY factor_id"
        ).fetchall()
        assert inventory == [("old", "active")], inventory
