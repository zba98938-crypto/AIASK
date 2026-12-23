"""Run maintenance helpers from a sibling cwd inside an isolated test workspace."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import runpy
import sqlite3
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "研究项目"
    root.mkdir()
    (root / "link").symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [str(SCRIPTS), *sys.path])
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.setenv("AIASK_RUNTIME_HOME", "runtime")
    for key in ("AIASK_SQLITE_PATH", "AKSHARE_MCP_SQLITE_PATH"):
        monkeypatch.delenv(key, raising=False)
    return root


def load(script):
    return runpy.run_path(str(SCRIPTS / f"{script}.py"))


@pytest.mark.parametrize(("script", "copy_name"), [
    ("strategy-incubation-history-replay", "_copy_sqlite_database"),
    ("ops/_shadow_common", "copy_shadow_database"),
])
def test_shadow_copy_reads_caller_input_but_only_replaces_a_project_db(project, script, copy_name):
    with closing(sqlite3.connect("source.sqlite3")) as db:
        db.execute("CREATE TABLE sample (n)")
    copy_db = load(script)[copy_name]
    output = project / "data/shadow.sqlite3"
    result = copy_db(Path("source.sqlite3"), Path("data/shadow.sqlite3"))
    assert result["shadow_db"] == str(output)
    assert output.is_file() and not (project.parent / "data").exists()
    outside = project.parent / "other.sqlite3"
    outside.write_bytes(b"original")
    for target in (outside, Path("../other.sqlite3"), Path("link/other.sqlite3")):
        with pytest.raises(ValueError, match="project"):
            copy_db(Path("source.sqlite3"), target, overwrite=True)
    assert outside.read_bytes() == b"original"


def test_shadow_report_checks_final_filename_and_batch_id(project):
    shadow = load("ops/_shadow_common")
    base = shadow["shadow_report_dir"]("reports", "trial")
    assert base == project / "reports/trial"
    shadow["write_json"](base / "manifest.json", {"count": 0})
    assert json.loads((base / "manifest.json").read_text()) == {"count": 0}
    outside = project.parent / "wrong.json"
    (base / "summary.json").symlink_to(outside)
    with pytest.raises(ValueError, match="project"):
        shadow["write_json"](base / "summary.json", {})
    with pytest.raises(ValueError, match="project"):
        shadow["shadow_report_dir"]("reports", "../../escape")
    assert not outside.exists()


def test_mutating_commands_refuse_escaped_overrides_before_opening_databases(project, monkeypatch):
    seed = load("seed_strategy_factory_theme_graph")["seed"]
    purge = load("ops/purge_weekend_snapshot_rows")["main"]
    repair = load("factories/repair_incubation_warmup_pool")["main"]
    backfill = load("backfill_hitrate_stuck_outcomes")["load_db"]
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened a database"))
    with pytest.raises(ValueError, match="project"):
        asyncio.run(seed("link/seed.db"))
    with pytest.raises(ValueError, match="project"):
        purge(["--db", "link/purge.db", "--apply"])
    with pytest.raises(ValueError, match="project"):
        backfill("link/backfill.db")
    for options in (["--execute", "--db", "link/state.db"], ["--execute", "--output", "link/report.json"]):
        monkeypatch.setattr(sys, "argv", ["repair", *options])
        with pytest.raises(ValueError, match="project"):
            repair()


def test_retention_rejects_escaped_backup_before_deleting(project):
    tool = load("ops/db_retention")
    db = project / "history.sqlite3"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE strategy_task_runs(strategy_id, task_name, started_at, completed_at)")
        conn.executemany(
            "INSERT INTO strategy_task_runs VALUES ('s', 'task', '2000-01-01', '2000-01-01')",
            [(), (), ()],
        )
        conn.commit()
        with pytest.raises(ValueError, match="project"):
            tool["main"](["--db", str(db), "--table", "strategy_task_runs", "--apply",
                          "--min-keep", "1", "--partition-keep", "0", "--backup-dir", "link/backups"])
        assert conn.execute("SELECT COUNT(*) FROM strategy_task_runs").fetchone()[0] == 3


def test_audit_checks_both_generated_files_before_writing(project):
    with closing(sqlite3.connect("history.sqlite3")) as conn:
        conn.execute("CREATE TABLE strategy_factory_runs (run_id, started_at)")
        conn.execute("CREATE TABLE strategy_quality_reports(strategy_id, report_type, passed, summary,"
                     "quality_gate, validation_report, backtest_metrics, created_at)")
        conn.execute("INSERT INTO strategy_factory_runs VALUES ('r1', '2026-01-01')")
        conn.commit()
    audit = load("audit_gate3_statistical_metrics")["_audit"]
    args = SimpleNamespace(db="history.sqlite3", output="summary", format="both")
    outside = project.parent / "other.json"
    (project / "summary.json").symlink_to(outside)
    with pytest.raises(ValueError, match="project"):
        audit(args)
    assert not (project / "summary.md").exists() and not outside.exists()


@pytest.mark.parametrize("sidecar", ["-wal", "-shm", "-journal"])
def test_escaped_database_companions_block_explicit_writes(project, monkeypatch, sidecar):
    (project / ("one.db" + sidecar)).symlink_to(project.parent / "companion")
    seed = load("seed_strategy_factory_theme_graph")["seed"]
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened a database"))
    with pytest.raises(ValueError, match="project"):
        asyncio.run(seed("one.db"))


@pytest.mark.parametrize(("script", "writer"), [
    ("ops/run_sidecars", "_write_json_atomic"),
    ("factories/monitor_factory_quality", "_write_json"),
])
def test_supervisor_writes_state_in_project_and_checks_temporary_name(project, script, writer):
    write = load(script)[writer]
    write(Path("reports/status.json"), {"ready": True})
    assert json.loads((project / "reports/status.json").read_text()) == {"ready": True}
    outside = project.parent / "wrong.json"
    (project / "bad.json.tmp").symlink_to(outside)
    with pytest.raises(ValueError, match="project"):
        write(project / "bad.json", {})
    assert not outside.exists()


@pytest.mark.parametrize("script", ["ops/run_sidecars", "monitoring/monitor_strategy_factory_rounds"])
def test_monitor_checks_runtime_children_before_startup(project, script):
    runtime = project / "runtime"
    runtime.mkdir()
    (runtime / ("run" if script.startswith("ops/") else "reports")).symlink_to(project.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="project"):
        load(script)


def test_migration_backup_rejects_linked_directory(project, monkeypatch):
    monkeypatch.setenv("AIASK_SQLITE_PATH", "selected.sqlite3")
    monkeypatch.syspath_prepend(str(SCRIPTS / "factories"))
    monkeypatch.delitem(sys.modules, "_paths", raising=False)
    (project / "selected.sqlite3").write_bytes(b"original")
    (project / "backups").symlink_to(project.parent, target_is_directory=True)
    try:
        with pytest.raises(ValueError, match="project"):
            load("factories/migrate_schema_status_to_incubating")["backup_database"]()
        assert not list(project.parent.glob("*.before_schema_migration_*"))
    finally:
        sys.modules.pop("_paths", None)


@pytest.mark.parametrize("script", ["backfill_p0_data", "install_advanced_calibration"])
def test_preflight_reports_before_bulk_or_installer_operations(project, monkeypatch, script):
    entry = load(script)["main"]
    monkeypatch.setattr(sys, "argv", [script, "--report-path", "link/bad.json"])
    with pytest.raises(ValueError, match="project"):
        asyncio.run(entry()) if script == "backfill_p0_data" else entry()


def test_factory_observer_validates_detached_log_before_forking(project, monkeypatch):
    entry = load("factories/monitor_factory_quality")["main"]
    monkeypatch.setattr(sys, "argv", ["observe", "--daemon", "--log", "link/detached.log"])
    monkeypatch.setitem(entry.__globals__, "_daemonize", lambda *a: pytest.fail("started worker"))
    with pytest.raises(ValueError, match="project"):
        entry()
