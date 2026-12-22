"""Regressions for scheduler operations that previously constructed an MCP tool."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest


def test_business_services_never_import_mcp_tools():
    root = Path(__file__).resolve().parents[1] / "src/akshare_mcp"
    edges = []

    def record(module, path, lineno):
        if module == "akshare_mcp.tools" or module.startswith("akshare_mcp.tools."):
            edges.append(f"{path.relative_to(root)}:{lineno} -> {module}")

    for group in ("services", "adapters", "integration"):
        for path in sorted((root / group).rglob("*.py")):
            package = ".".join(path.parent.relative_to(root.parent).parts)
            for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        record(alias.name, path, node.lineno)
                elif isinstance(node, ast.ImportFrom):
                    name = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                    record(name, path, node.lineno)
                    for alias in node.names:
                        record(name + "." + alias.name, path, node.lineno)
                elif isinstance(node, ast.Call) and node.args:
                    name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                    if name in {"__import__", "import_module"} and isinstance(node.args[0], ast.Constant):
                        target = node.args[0].value
                        if isinstance(target, str):
                            record(importlib.util.resolve_name(target, package), path, node.lineno)
    assert edges == []


@pytest.mark.asyncio
async def test_scheduler_shares_validation_and_registry_without_manager(monkeypatch):
    from akshare_mcp.services.factor_scheduler import FactorScheduler
    from akshare_mcp.services.factors.research import FactorResearch, ResearchResult

    scheduler = FactorScheduler()
    codes = ["000001", "000002", "000003", "000004"]
    monkeypatch.setattr(scheduler, "_resolve_validation_codes", lambda payload: codes)
    requests = []

    class Research(FactorResearch):
        async def validate(self, options, *, code=None):
            requests.append(options)
            if options["candidate"]["name"] == "b":
                return ResearchResult.failure("insufficient_coverage")
            return ResearchResult({"artifact_id": "committed"})
        async def registry_summary(self, *, codes, limit):
            assert limit == 200 and len(codes) == 4
            return {"summary": {"governed_active_count": 2, "blocked_active_count": 1}}
        async def active_pool(self, *, codes, limit):
            assert limit == 200 and len(codes) == 4
            return {"active_pool": {"count": 3, "strict_count": 2, "provisional_count": 1}}

    result = await scheduler._run_llm_validation_cycle(
        Research(object()), {"success": True, "data": {"candidates": [{"name": "a"}, {"name": "b"}]}},
    )
    assert [req["candidate"]["name"] for req in requests] == ["a", "b"]
    assert all(req["codes"] == codes and req["write_memory"] and req["persist_artifact"] for req in requests)
    assert result["status"] == "partial"
    assert result["validation_artifact_ids"] == ["committed"]
    assert result["failed_candidates"][0]["error"] == "insufficient_coverage"
    assert result["registry_refresh_status"] == "success"
    assert result["governed_active_count_after_run"] == 2
    assert result["active_pool_provisional_count_after_run"] == 1


@pytest.mark.asyncio
async def test_retraining_calls_replay_and_validation_without_manager(monkeypatch):
    from akshare_mcp.services.factors.research import FactorResearch, ResearchResult, retraining

    codes = ["000001", "000002", "000003", "000004"]
    writes = []
    plan = {"strategy": "quant_model_retrain_plan", "payload": {"codes": codes, "target_models": [
        {"source_generation_artifact_id": "generation", "candidate_index": 0},
        {"source_generation_artifact_id": "missing"},
    ]}}
    generation = {"payload": {"candidates": [{"name": "a", "family": "value"}]}}

    async def lookup(key):
        return {"plan": plan, "generation": generation}.get(key)
    async def persist(row):
        writes.append(row)
    async def update_registry(**kwargs):
        assert kwargs["deployment_stage"] == "challenger"
        assert kwargs["validation_item"]["artifact_id"] == "validation"
        return {"artifact_id": "entry"}

    class Research(FactorResearch):
        async def replay(self, options):
            assert options["persist_artifact"] and options["codes"] == codes
            if options["artifact_id"] == "missing":
                return ResearchResult.failure("missing_generation")
            return ResearchResult({"artifact_id": "episode", "outcomes": [{"status": "validated", "candidate_index": 0}]})
        async def validate(self, options, *, code=None):
            assert options["candidate"] == generation["payload"]["candidates"][0]
            return ResearchResult({"artifact_id": "validation", "rating": {"grade": "B"}})

    monkeypatch.setattr(retraining, "get_artifact_async", lookup)
    monkeypatch.setattr(retraining, "register_artifact_async", persist)
    monkeypatch.setattr(retraining, "_persist_model_registry_entry", update_registry)
    result = await Research(object()).retrain({"artifact_id": "plan", "execution_mode": "scheduled",
                                              "output_artifact_id": "run"})
    assert result.error is None
    run = result.data["run"]
    assert run["status"] == "partial" and run["execution_mode"] == "scheduled"
    assert run["failures"][0]["error"] == "missing_generation"
    assert run["registry_artifact_ids"] == ["entry"]
    assert run["replay_artifact_ids"] == ["episode"]
    assert [item["artifact_id"] for item in writes] == ["run", "plan"]
    assert writes[-1]["payload"]["last_run_status"] == "partial"
    assert writes[-1]["payload"]["run_count"] == 1


@pytest.mark.asyncio
async def test_model_scheduler_never_probes_tool_registration(monkeypatch):
    from akshare_mcp.services import model_retrain_scheduler
    from akshare_mcp.services.factors.research import FactorResearch, ResearchResult
    from akshare_mcp import storage

    seen = []
    db = object()
    async def retrain(self, options):
        assert self.db is db
        seen.append(options)
        return ResearchResult.failure("no_plan")

    monkeypatch.setattr(storage, "get_db", lambda: db)
    monkeypatch.setattr(FactorResearch, "retrain", retrain)
    result = await model_retrain_scheduler._default_execute_plan("P", {"codes": ["600519"]}, reason="scheduled")
    assert result["success"] is False and result["error"] == "no_plan"
    assert seen == [{"artifact_id": "P", "execution_mode": "scheduled", "scheduler_reason": "scheduled", "codes": ["600519"]}]


@pytest.mark.asyncio
async def test_manager_retains_metadata_and_validation_failure_details(monkeypatch):
    from akshare_mcp.services.factors.research import FactorResearch, ResearchResult
    from akshare_mcp.tools.managers import quant_manager as manager

    monkeypatch.setattr(manager, "get_db", lambda: "fixture")
    async def validate(self, options, *, code=None):
        assert self.db == "fixture" and code == "000001"
        assert options["persist_artifact"] is False and options["write_memory"] is False
        return ResearchResult.failure("no_data", data={"coverage": None, "reason": "source_missing"})

    monkeypatch.setattr(FactorResearch, "validate", validate)
    result = await manager.quant_manager("validate_factor_candidate", code="000001",
                                         kwargs='{"dry_run":true,"persist_artifact":true}')
    assert result["success"] is False
    assert result["data"] == {"coverage": None, "reason": "source_missing"}
    assert result["meta"]["trace_id"].startswith("quant_manager:validate_factor_candidate:")
    assert result["meta"]["side_effect"]["dry_run"] is True


@pytest.mark.asyncio
async def test_tool_and_scheduler_agree_on_generation_failure_before_provider_access(monkeypatch):
    from akshare_mcp.services.factors.research import FactorResearch
    from akshare_mcp.tools.managers import quant_manager as manager

    db = object()
    monkeypatch.setattr(manager, "get_db", lambda: db)
    outcome = await FactorResearch(db).generate({})
    wire = await manager.quant_manager("llm_factor_mining", kwargs={})
    assert outcome.error and outcome.error == wire["error"]
    assert wire["meta"]["tool_version"] == "v1.2"
    assert wire["success"] is False


@pytest.mark.asyncio
async def test_replay_retains_partial_validation_errors_and_does_not_persist(monkeypatch):
    from akshare_mcp.services.factors.research import FactorResearch, ResearchResult, replay

    async def lookup(key):
        assert key == "generation"
        return {"strategy": "quant_llm_factor_mining", "payload": {
            "candidates": [{"name": "a"}, {"name": "b"}],
            "codes": ["000001", "000002", "000003", "000004"],
        }}

    async def validate(self, options):
        assert options["persist_artifact"] is False
        if options["candidate"]["name"] == "b":
            raise ValueError("insufficient history")
        return ResearchResult({"rating": {"grade": "A", "total_score": 80.0}})

    monkeypatch.setattr(replay, "get_artifact_async", lookup)
    monkeypatch.setattr(replay, "register_artifact", lambda row: pytest.fail("unexpected write"))
    monkeypatch.setattr(FactorResearch, "validate", validate)
    result = await FactorResearch(object()).replay({"artifact_id": "generation", "persist_artifact": False})
    assert result.error is None
    assert result.data["outcomes"][0]["grade"] == "A"
    assert result.data["outcomes"][1]["error"] == "insufficient history"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [None, "validation_unavailable"])
async def test_nested_scheduler_wire_retains_generation_metadata(monkeypatch, error):
    from akshare_mcp.services import factor_scheduler
    from akshare_mcp.services.factors.research import ResearchResult
    from akshare_mcp.tools.managers import quant_mgr_scheduler as adapter

    item = ResearchResult({"candidates": []} if error is None else None, ["services.factor_prompt_builder"], error)
    raw = {"run_id": "fixture", "llm_mining": item.report()}
    class Fake:
        async def run_once(self):
            return raw
        def status(self):
            return {"last_result": raw}

    monkeypatch.setattr(factor_scheduler, "get_factor_scheduler", Fake)
    monkeypatch.setattr(adapter, "_RUN_NOW_TASK", None)
    monkeypatch.setattr(adapter, "_RUN_NOW_THREAD", None)
    ok = lambda data: data
    status = await adapter.handle_scheduler_status(ok=ok)
    dry = await adapter.handle_scheduler_run_now(ok=ok, kw={"dry_run": True})
    sync = await adapter.handle_scheduler_run_now(ok=ok, kw={"run_async": False})
    for result in (status["last_result"], dry["scheduler_status"]["last_result"], sync["result"]):
        response = result["llm_mining"]
        assert response["success"] is (error is None)
        assert response["error"] == error and response["data"] == item.data
        assert response["cached"] is False and response["source"] and response["timestamp"]
        assert response["meta"]["tool_version"] == "v1.2"
        assert response["meta"]["source_chain"] == item.source_chain
        assert response["meta"]["trace_id"].startswith("quant_manager:llm_factor_mining:")
    assert "meta" not in raw["llm_mining"]


@pytest.mark.asyncio
async def test_execute_retrain_dry_run_never_mutates_any_artifact(monkeypatch):
    from akshare_mcp.services.factors.research import FactorResearch, retraining
    from akshare_mcp.tools.managers import quant_manager as manager

    async def lookup(key):
        return {"strategy": "quant_model_retrain_plan", "payload": {
            "target_models": [{"source_generation_artifact_id": "gen"}], "run_count": 9,
        }}
    async def forbidden(*args, **kwargs):
        pytest.fail("dry-run must not start a retrain or write to storage")

    monkeypatch.setattr(manager, "get_db", object)
    monkeypatch.setattr(retraining, "get_artifact_async", lookup)
    monkeypatch.setattr(retraining, "register_artifact_async", forbidden)
    monkeypatch.setattr(retraining, "_persist_model_registry_entry", forbidden)
    monkeypatch.setattr(FactorResearch, "validate", forbidden)
    monkeypatch.setattr(FactorResearch, "replay", forbidden)
    options = {"op": "execute_retrain", "artifact_id": "plan", "dry_run": True,
               "persist_artifact": True, "write_memory": True, "update_registry": True}
    wire = await manager.quant_manager("model_registry", kwargs=options)
    direct = (await FactorResearch(object()).retrain(options)).require_data()
    assert wire["success"] is True
    assert wire["data"] == direct
    assert direct["plan"]["run_count"] == 9 and direct["artifact_id"] is None
    assert direct["run"]["status"] == "dry_run"
    assert direct["run"]["execution_summary"]["target_model_count"] == 1
    assert direct["run"]["execution_summary"]["registry_update_count"] == 0


@pytest.mark.asyncio
async def test_mining_exception_preserves_scheduler_status_and_sync_result(monkeypatch):
    from akshare_mcp import storage
    from akshare_mcp.services import factor_scheduler
    from akshare_mcp.services.factors.research import FactorResearch
    from akshare_mcp.tools.managers import quant_mgr_scheduler as adapter

    scheduler = factor_scheduler.FactorScheduler(universe=["000001"])
    scheduler._skip_dynamic_universe = True

    async def prepare(**kwargs):
        return {"status": "ready", "before": {"ready": True}}

    async def batch(*args):
        return {"computed_count": 1, "error_count": 0}

    async def raise_error(*args):
        raise RuntimeError("test generation failed")

    monkeypatch.setenv("FACTOR_LLM_ENABLED", "1")
    monkeypatch.setenv("FACTOR_SCHEDULER_LLM_MINING", "1")
    monkeypatch.setattr(storage, "get_db", object)
    monkeypatch.setattr(factor_scheduler, "get_factor_scheduler", lambda: scheduler)
    monkeypatch.setattr(scheduler, "_prepare_llm_provider", prepare)
    monkeypatch.setattr(scheduler, "_provider_status", lambda: {"ready": True})
    monkeypatch.setattr(scheduler, "_compute_factor_batch", batch)
    monkeypatch.setattr(FactorResearch, "generate", raise_error)
    monkeypatch.setattr(adapter, "_RUN_NOW_TASK", None)
    monkeypatch.setattr(adapter, "_RUN_NOW_THREAD", None)
    sync = await adapter.handle_scheduler_run_now(ok=dict, kw={"run_async": False})
    status = await adapter.handle_scheduler_status(ok=dict)
    for result in (sync["result"], status["last_result"]):
        mining = result["llm_mining"]
        assert mining["error"] == "test generation failed"
        assert mining["success"] is False and mining["data"] is None
        assert mining["meta"]["source_chain"] == ["quant_manager"]
        assert mining["provider_health"]["ready"] is True
        assert result["llm_validation"]["status"] == "failed"
    assert sync["result"]["llm_mining"] == status["last_result"]["llm_mining"]
