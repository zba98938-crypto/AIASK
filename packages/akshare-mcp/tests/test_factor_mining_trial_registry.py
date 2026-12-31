"""Search history survives quick screening, strict limits and SQLite readback."""

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from akshare_mcp.services import factor_validation_pipeline
from akshare_mcp.services.factor_mining_factory.engines.base import FactorCandidate
from akshare_mcp.services.factor_mining_factory.factory import FactorMiningFactory
from akshare_mcp.services.factor_mining_factory.pool.storage import (
    ensure_factor_pool_tables,
    save_mining_run,
)
from strategy_factory.application.factor_mining.orchestrator import FactorMiningOrchestrator
from strategy_factory.application.factor_mining.trials import FactorTrialRegistry


@pytest.mark.asyncio
async def test_skipped_cycle_persists_empty_family_and_universe_evidence(tmp_path):
    path = tmp_path / "skipped.sqlite3"
    health = {"point_in_time": False, "rejected_codes": {"600000": "missing_kline_history"}}
    with sqlite3.connect(path) as conn:
        db = SimpleNamespace(conn=conn)
        provider = SimpleNamespace(
            get_db=AsyncMock(return_value=db), ensure_persistent_pool=ensure_factor_pool_tables,
            build_mining_context=AsyncMock(return_value=SimpleNamespace(
                validation_codes=["600001"], validation_universe_health=health,
            )), install_quick_evidence_evaluators=AsyncMock(),
            get_active_pool_size=lambda: 0, persist_mining_run=save_mining_run,
        )
        report = await FactorMiningOrchestrator(provider).run_cycle(codes=["600000", "600001"])
        assert report["success"] and report["skipped"]
        provider.install_quick_evidence_evaluators.assert_not_called()
    with sqlite3.connect(path) as reader:
        status, payload = reader.execute(
            "SELECT status, report FROM factor_mining_runs WHERE run_id=?", (report["run_id"],),
        ).fetchone()
    stored = json.loads(payload)
    assert status == "skipped"
    assert stored["validation_universe_health"] == health
    registry = stored["quality_summary"]["trial_registry"]
    assert registry["trial_family_id"] == report["run_id"]
    assert registry["recorded_trial_count"] == 0
    assert registry["validation_codes"] == ["600001"]


def candidate(window, *, inputs=None, engine="rule_seed"):
    return FactorCandidate(
        name="reused_name", hypothesis="price trend", family="momentum",
        expression_dsl=f"ts_mean(close, {window})", inputs=inputs or ["close"],
        generation_engine=engine,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("strict_limit, expected_strict", [(1, 1), (0, 2)])
async def test_cycle_persists_unselected_trials_and_uses_same_denominator(
    tmp_path, monkeypatch, strict_limit, expected_strict,
):
    path = tmp_path / "trials.sqlite3"
    conn = sqlite3.connect(path)
    db = SimpleNamespace(conn=conn)
    await ensure_factor_pool_tables(db)
    factory = FactorMiningFactory()
    context = SimpleNamespace(validation_codes=[f"{n:06d}" for n in range(120)])
    early, failed, first, second, deferred = [candidate(i) for i in range(2, 7)]
    observed_strict_counts = []

    async def validate(_db, spec, **kwargs):
        if kwargs["stage"] == "strict":
            observed_strict_counts.append(kwargs["recorded_trial_count"])
            return {"success": False, "stage": "strict"}
        return {
            "passed": spec["expression_dsl"] != failed.expression_dsl,
            "available": True, "fail_reasons": [],
        }

    monkeypatch.setenv("FACTOR_MINING_STRICT_VALIDATION_CANDIDATE_LIMIT", str(strict_limit))
    monkeypatch.setattr(factor_validation_pipeline, "validate_factor_candidate_pipeline", validate)
    monkeypatch.setattr(
        "akshare_mcp.services.factor_mining_factory.quick_evidence.QuickEvidenceEvaluator._from_validation_result",
        lambda _self, result: result,
    )

    async def search(**_kwargs):
        await context.quick_evidence_evaluator(early)
        return [failed, first, second]

    def install(local_db, local_context):
        return factory._install_quick_evidence_evaluators(local_db, local_context, max_evaluations=4)

    provider = SimpleNamespace(
        get_db=AsyncMock(return_value=db), ensure_persistent_pool=AsyncMock(),
        build_mining_context=AsyncMock(return_value=context), install_quick_evidence_evaluators=install,
        search_candidates=search,
        evolve_candidates=AsyncMock(return_value=[failed, first, second, deferred]),
        quick_filter_candidates=factory._quick_filter_candidates,
        validate_batch=factory._validate_batch, admit_batch=AsyncMock(return_value=[]),
        persist_admitted_factors=AsyncMock(), record_feedback=AsyncMock(),
        reappraise_quarantine_factors=AsyncMock(return_value={}),
        get_active_pool_size=lambda: 0, get_last_engines_used=lambda: ["rule_seed"],
        persist_mining_run=save_mining_run,
    )
    try:
        report = await FactorMiningOrchestrator(provider).run_cycle()
        assert report["success"], report
    finally:
        conn.close()

    with sqlite3.connect(path) as reader:
        row = reader.execute("SELECT report FROM factor_mining_runs WHERE run_id=?", (report["run_id"],)).fetchone()
    assert observed_strict_counts == [5] * expected_strict
    registry = json.loads(row[0])["quality_summary"]["trial_registry"]
    assert registry["trial_family_id"] == report["run_id"]
    assert registry["recorded_trial_count"] == 5
    rows = {trial["expression_dsl"]: trial for trial in registry["trials"]}
    assert set(rows) == {c.expression_dsl for c in (early, failed, first, second, deferred)}
    assert rows[early.expression_dsl]["events"]["quick_started"] == 1
    assert rows[failed.expression_dsl]["events"]["final_quick_rejected"] == 1
    assert rows[deferred.expression_dsl]["events"]["quick_budget_exhausted"] == 1
    assert registry["event_counts"]["strict_failed"] == expected_strict
    assert registry["event_counts"].get("strict_deferred", 0) == 2 - expected_strict


@pytest.mark.asyncio
async def test_quick_cache_never_reuses_validation_for_different_declared_fields(monkeypatch):
    from akshare_mcp.services.factor_mining_factory.quick_evidence import QuickEvidenceEvaluator

    async def validate(_db, spec, **_kwargs):
        return {"passed": spec["inputs"] == ["close"]}

    monkeypatch.setattr(factor_validation_pipeline, "validate_factor_candidate_pipeline", validate)
    monkeypatch.setattr(QuickEvidenceEvaluator, "_from_validation_result", lambda _self, result: result)
    evaluator = QuickEvidenceEvaluator(None, codes=[f"{i:06d}" for i in range(120)])
    assert (await evaluator.evaluate(candidate(2)))["passed"]
    assert (await evaluator.evaluate(candidate(2)))["passed"]
    assert not (await evaluator.evaluate(candidate(2, inputs=["volume"])))["passed"]
    assert evaluator.evaluation_count == 2


@pytest.mark.asyncio
async def test_rule_engine_records_generated_candidates_before_limit(monkeypatch):
    from akshare_mcp.services.factor_mining_factory.engines.base import SearchBudget
    from akshare_mcp.services.factor_mining_factory.engines.rule_engine import RuleSeedEngine

    engine = RuleSeedEngine()
    candidates = [candidate(2), candidate(3), candidate(4)]
    monkeypatch.setattr(engine, '_from_seed_library', lambda _count: candidates)
    registry = FactorTrialRegistry('rule_run', [])
    returned = await engine.generate(SimpleNamespace(trial_registry=registry), SearchBudget(candidate_count=1))
    assert len(returned) == 1
    trials = registry.snapshot()
    assert trials['event_counts']['engine_generated'] == 3
    assert trials['event_counts']['engine_output_limit'] == 2
    assert trials['event_counts'].get('quick_started', 0) == 0


@pytest.mark.asyncio
async def test_llm_sandbox_records_every_rejected_spec(monkeypatch):
    from akshare_mcp.services.factor_mining_factory.engines.base import SearchBudget
    from akshare_mcp.services.factor_mining_factory.engines.llm_engine import LLMSearchEngine

    engine = LLMSearchEngine()
    invalid = candidate(2, engine=engine.engine_id)
    invalid.expression_dsl = 'undefined_operator(close)'
    valid = candidate(3, engine=engine.engine_id)
    monkeypatch.setattr(engine, '_generation_chain', AsyncMock(return_value=[invalid, valid]))
    registry = FactorTrialRegistry('llm_run', [])
    returned = await engine.generate(SimpleNamespace(trial_registry=registry), SearchBudget(candidate_count=1))
    assert returned == [valid]
    trials = registry.snapshot()
    assert trials['event_counts']['engine_generated'] == 2
    assert trials['event_counts']['engine_structure_rejected'] == 1
    assert trials['event_counts']['engine_structure_passed'] == 1


@pytest.mark.asyncio
async def test_mcts_rollouts_are_recorded_separately_from_market_trials(monkeypatch):
    from akshare_mcp.services.factor_mining_factory.engines.base import SearchBudget
    from akshare_mcp.services.factor_mining_factory.engines.mcts_engine import MCTSSearchEngine

    engine = MCTSSearchEngine(simulations=30)
    expr = 'ts_mean(close, 5)'
    monkeypatch.setattr(engine, '_extract_best', lambda _root: expr)
    monkeypatch.setattr(
        'akshare_mcp.services.factor_mining_factory.engines.mcts_engine._build_expression_from_state',
        lambda _state: expr,
    )
    registry = FactorTrialRegistry('mcts_run', [])
    assert await engine.generate(SimpleNamespace(trial_registry=registry), SearchBudget(candidate_count=1))
    trials = registry.snapshot()
    assert trials['event_counts']['mcts_rollout'] == 30
    assert trials['event_counts'].get('quick_started', 0) == 0
    assert trials['structural_expressions'][0]['events']['mcts_rollout'] == 30


@pytest.mark.asyncio
async def test_run_report_readback_mismatch_rolls_back(tmp_path):
    path = tmp_path / 'tampered-report.sqlite3'
    with sqlite3.connect(path) as conn:
        db = SimpleNamespace(conn=conn)
        assert await ensure_factor_pool_tables(db)
        conn.executescript('''CREATE TRIGGER corrupt_run AFTER INSERT ON factor_mining_runs
            BEGIN UPDATE factor_mining_runs SET report = '{}' WHERE id = NEW.id; END;''')
        receipt = await save_mining_run(db, {'run_id': 'run_example', 'success': True})
        assert receipt['saved'] is False
        assert receipt['reason'] == 'mining_run_readback_mismatch'
        assert conn.execute('SELECT COUNT(*) FROM factor_mining_runs').fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('fails_with_exception', [True, False])
async def test_cycle_reports_failed_run_persistence(fails_with_exception):
    persist = (
        AsyncMock(side_effect=RuntimeError('DB down')) if fails_with_exception
        else AsyncMock(return_value={'saved': False, 'reason': 'db_down'})
    )
    provider = SimpleNamespace(
        get_db=AsyncMock(return_value=object()), ensure_persistent_pool=AsyncMock(),
        build_mining_context=AsyncMock(return_value=SimpleNamespace(validation_codes=list(range(120)))),
        install_quick_evidence_evaluators=lambda *_: None,
        search_candidates=AsyncMock(return_value=[]), evolve_candidates=AsyncMock(return_value=[]),
        quick_filter_candidates=AsyncMock(return_value=[]), validate_batch=AsyncMock(return_value=[]),
        admit_batch=AsyncMock(return_value=[]), persist_admitted_factors=AsyncMock(),
        record_feedback=AsyncMock(), reappraise_quarantine_factors=AsyncMock(return_value={}),
        get_active_pool_size=lambda: 0, get_last_engines_used=lambda: [], persist_mining_run=persist,
    )
    report = await FactorMiningOrchestrator(provider).run_cycle()
    assert report['success'] is False
    assert report['run_report_persistence']['saved'] is False
    assert report['quality_summary']['trial_registry']['trial_family_id'] == report['run_id']
    persist.assert_awaited_once()
