"""Keep diagnostic and maintenance defaults on the selected project database."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import pytest

from aiask_quant_core.runtime_paths import resolve_sqlite_path

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "样本"
    root.mkdir()
    (root / ".env").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [str(SCRIPTS), *sys.path])
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.setenv("AIASK_RUNTIME_HOME", "private")
    monkeypatch.delenv("AIASK_SQLITE_PATH", raising=False)
    monkeypatch.delenv("AKSHARE_MCP_SQLITE_PATH", raising=False)
    with patch.dict(os.environ):
        yield root


@pytest.mark.parametrize("script", ["diagnostics/check_hitrate_evidence_gates.py", "ops/maintenance/check_prediction_outcome_backlog.py"])
def test_missing_database_diagnostics_report_project_default_without_creating_it(project, script):
    main = runpy.run_path(str(SCRIPTS / script))["main"]
    expected = project / "private/data/db/akshare_mcp.sqlite3"
    with pytest.raises(SystemExit) as exc:
        main([])
    assert str(expected) in str(exc.value)
    assert not expected.exists()


def test_matrix_preview_respects_selected_runtime_without_an_override(project):
    runpy.run_path(str(SCRIPTS / "testing/scenarios/run_matrix_planner_dryrun.py"))
    assert resolve_sqlite_path() == project / "private/data/db/akshare_mcp.sqlite3"


def test_replay_and_gate_audit_prefer_project_relative_primary_over_alias(project, monkeypatch):
    replay = runpy.run_path(str(SCRIPTS / "testing/scenarios/strategy-incubation-history-replay.py"))
    audit = runpy.run_path(str(SCRIPTS / "monitoring/audit_gate3_statistical_metrics.py"))
    assert replay["_resolve_default_source_db"](project) == project / "private/data/db/akshare_mcp.sqlite3"
    monkeypatch.setenv("AIASK_SQLITE_PATH", "primary.sqlite3")
    monkeypatch.setenv("AKSHARE_MCP_SQLITE_PATH", "alternate.sqlite3")
    assert replay["_resolve_default_source_db"](project) == project / "primary.sqlite3"
    assert audit["_load_db_path"]() == project / "primary.sqlite3"


def test_theme_seed_writes_only_the_selected_database(project, monkeypatch):
    seed = runpy.run_path(str(SCRIPTS / "ops/maintenance/seed_strategy_factory_theme_graph.py"))["seed"]
    monkeypatch.setenv("AIASK_SQLITE_PATH", "primary.sqlite3")
    monkeypatch.setenv("AKSHARE_MCP_SQLITE_PATH", "alternate.sqlite3")
    primary = project / "primary.sqlite3"
    with sqlite3.connect(primary) as con:
        con.executescript("""
            CREATE TABLE strategy_factory_theme_nodes(theme_code, theme_name, breadth, default_horizon,
                 aliases, industry_tags, shock_detection_profile, benchmark_index_code, description);
            CREATE TABLE strategy_factory_theme_edges(source_theme_code, target_theme_code, relation_type,
                 direction_sign, magnitude_factor, lag_days, confidence, confidence_source);
        """)
    try:
        asyncio.run(seed())
        assert con.execute("SELECT count(*) FROM strategy_factory_theme_nodes").fetchone()[0] > 0
    finally:
        con.close()
    assert not (project / "alternate.sqlite3").exists()
    assert not (project.parent / "alternate.sqlite3").exists()


def test_round_monitor_resolves_relative_overrides_against_the_project(project, monkeypatch):
    monkeypatch.setenv("AIASK_SQLITE_PATH", "evidence.sqlite3")
    monitor = runpy.run_path(str(SCRIPTS / "monitoring/monitor_strategy_factory_rounds.py"))
    assert Path(monitor["DB_PATH"]) == project / "evidence.sqlite3"
    assert Path(monitor["REPORT_PATH"]).is_relative_to(project / "private/reports")


@pytest.mark.parametrize("script", [
    "query/_check_v5_pr1_in_db.py", "query/_query_incubation_status.py", "query/_query_p0_baseline.py",
    "gray/_gray_phase1_runner.py", "gray/_gray_phase_full.py", "gray/_run_incubation_factory.py",
    "gray/_test_density_cycle.py",
])
def test_legacy_scripts_select_project_db_before_starting_any_job(project, monkeypatch, script):
    class DatabaseSelected(BaseException):
        pass

    def stop_at_connect(path, *args, **kwargs):
        raise DatabaseSelected(path, kwargs.get("uri"))

    # A few historical entries start work on import. Stop before opening a file
    # or executing a real job, even if a later change reorders their preflight.
    monkeypatch.setattr(sqlite3, "connect", stop_at_connect)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("spawn before path check"))
    with pytest.raises(DatabaseSelected) as reached:
        namespace = runpy.run_path(str(SCRIPTS / "legacy/dev_v1_ops" / script))
        if "db_paper_snapshot" in namespace:
            namespace["db_paper_snapshot"]()
        else:
            namespace["db_snapshot"]()
    expected = project / "private/data/db/akshare_mcp.sqlite3"
    assert reached.value.args == (expected.as_uri() + "?mode=ro", True)


def test_replay_bootstrap_uses_moved_scenario_checkout_root(project, monkeypatch):
    from strategy_factory import runtime_bootstrap

    replay = runpy.run_path(str(SCRIPTS / "testing/scenarios/strategy-incubation-history-replay.py"))
    captured = {}
    monkeypatch.setattr(runtime_bootstrap, "ensure_factory_runtime", lambda **kwargs: captured.update(kwargs))

    repo = replay["_bootstrap_runtime"]()

    assert repo == SCRIPTS.parent
    assert captured["project_root"] == SCRIPTS.parent
