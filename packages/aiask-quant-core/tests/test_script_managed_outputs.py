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
    ("testing/scenarios/strategy-incubation-history-replay", "_copy_sqlite_database"),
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
    seed = load("ops/maintenance/seed_strategy_factory_theme_graph")["seed"]
    purge = load("ops/purge_weekend_snapshot_rows")["main"]
    repair = load("ops/factories/repair_incubation_warmup_pool")["main"]
    backfill = load("data/backfill/backfill_hitrate_stuck_outcomes")["load_db"]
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
    audit = load("monitoring/audit_gate3_statistical_metrics")["_audit"]
    args = SimpleNamespace(db="history.sqlite3", output="summary", format="both")
    outside = project.parent / "other.json"
    (project / "summary.json").symlink_to(outside)
    with pytest.raises(ValueError, match="project"):
        audit(args)
    assert not (project / "summary.md").exists() and not outside.exists()


@pytest.mark.parametrize("sidecar", ["-wal", "-shm", "-journal"])
def test_escaped_database_companions_block_explicit_writes(project, monkeypatch, sidecar):
    (project / ("one.db" + sidecar)).symlink_to(project.parent / "companion")
    seed = load("ops/maintenance/seed_strategy_factory_theme_graph")["seed"]
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened a database"))
    with pytest.raises(ValueError, match="project"):
        asyncio.run(seed("one.db"))


@pytest.mark.parametrize(("script", "writer"), [
    ("ops/run_sidecars", "_write_json_atomic"),
    ("monitoring/monitor_factory_quality", "_write_json"),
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
    (project / "selected.sqlite3").write_bytes(b"original")
    (project / "backups").symlink_to(project.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="project"):
        load("ops/factories/migrate_schema_status_to_incubating")["backup_database"]()
    assert not list(project.parent.glob("*.before_schema_migration_*"))


@pytest.mark.parametrize("script", ["data/backfill/backfill_p0_data", "dependencies/install_advanced_calibration"])
def test_preflight_reports_before_bulk_or_installer_operations(project, monkeypatch, script):
    entry = load(script)["main"]
    monkeypatch.setattr(sys, "argv", [script, "--report-path", "link/bad.json"])
    with pytest.raises(ValueError, match="project"):
        asyncio.run(entry()) if script == "data/backfill/backfill_p0_data" else entry()


def test_factory_observer_validates_detached_log_before_forking(project, monkeypatch):
    entry = load("monitoring/monitor_factory_quality")["main"]
    monkeypatch.setattr(sys, "argv", ["observe", "--daemon", "--log", "link/detached.log"])
    monkeypatch.setitem(entry.__globals__, "_daemonize", lambda *a: pytest.fail("started worker"))
    with pytest.raises(ValueError, match="project"):
        entry()


def test_code_graph_corpus_uses_project_outputs_and_refuses_linked_children(project):
    build = load("code_graph/build_aiask_graphify_corpus")["build_corpus"]
    (project / "pytest.ini").write_text("[pytest]\n")
    history = project / "reports/corpus"
    with pytest.raises(ValueError, match="scratch"):
        build(project, Path("reports/corpus"))
    assert not history.exists()

    scratch = Path(".aiask-local/evidence/code-graph/scratch")
    result = build(project, scratch / "corpus")
    assert Path(result["corpus"]) == project / scratch / "corpus"
    assert (project / scratch / "corpus/pytest.ini").read_text() == "[pytest]\n"
    target = project / scratch / "another"
    target.mkdir()
    outside = project.parent / "copied"
    (target / "pytest.ini").symlink_to(outside)
    with pytest.raises(ValueError, match="overwrite"):
        build(project, target)
    assert (target / "pytest.ini").is_symlink()
    assert not outside.exists()
    with pytest.raises(ValueError, match="project"):
        build(project, Path("link/copied"))
    assert not outside.exists()


def test_graph_curator_refuses_linked_generated_filename(project):
    write_graph = load("code_graph/curate_aiask_graph")["_write_graph"]
    outside = project.parent / "copied.json"
    (project / "tests.graph.json").symlink_to(outside)
    with pytest.raises(ValueError, match="project"):
        write_graph(project / "tests.graph.json", [], [], meta={})
    assert not outside.exists()


def test_profile_export_checks_child_files_and_keeps_previous_contents(project, monkeypatch):
    export = load("dependencies/profiles")["export"]
    monkeypatch.setitem(export.__globals__, "profiles", lambda _: {Path("requirements/local.txt"): "data"})
    outside = project.parent / "outside.txt"
    (project / "requirements").mkdir()
    (project / "requirements/local.txt").symlink_to(outside)
    with pytest.raises(ValueError, match="project"):
        export(project)
    assert not outside.exists()


def test_bootstrap_rejects_out_of_tree_target_before_spawning_a_command(project, monkeypatch):
    import subprocess

    (project / "pyproject.toml").write_text("")
    bootstrap = load("dependencies/aiask_venv_bootstrap")["bootstrap"]
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("started interpreter"))
    with pytest.raises(ValueError, match="project"):
        bootstrap(aiask_root=project, venv_dir=Path("link/venv"), dry_run=True)


def test_launchd_resolves_relative_outputs_and_rejects_indirect_log_writes(project):
    import plistlib

    render = runpy.run_path(str(ROOT / "deploy/launchd/render.py"))["render"]
    for script in ("packages/strategy-factory/src/strategy_factory/cli/supervisor.py", "scripts/ops/run_sidecars.py"):
        target = project / script
        target.parent.mkdir(parents=True)
        target.touch()
    files = render(project, Path(sys.executable), Path("private"), Path("generated"))
    assert len(files) == 2
    for path in files:
        assert path.parent == project / "generated"
        config = plistlib.loads(path.read_bytes())
        assert config["EnvironmentVariables"]["AIASK_RUNTIME_HOME"] == str(project / "private")
        assert config["ProgramArguments"][0] == sys.executable
        if config["Label"] == "com.aiask.factories":
            assert config["ProgramArguments"][2:4] == ["-m", "strategy_factory.cli.supervisor"]
            assert config["EnvironmentVariables"]["AIASK_PROJECT_ROOT"] == str(project)
    assert not (project / "private").exists()
    runtime = project / "private"
    runtime.mkdir()
    (runtime / "logs").symlink_to(project.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="project"):
        render(project, Path(sys.executable), runtime, project / "rejected")
    assert not (project / "rejected").exists()


def test_shell_preflight_rejects_linked_cache_before_running_commands(project):
    import os
    import subprocess

    runtime = project / "runtime"
    (runtime / "cache").mkdir(parents=True)
    (runtime / "cache/numba").symlink_to(project.parent, target_is_directory=True)
    (project / "scripts").symlink_to(SCRIPTS, target_is_directory=True)
    probe = 'source "$1" && echo started'
    result = subprocess.run(
        ["/bin/bash", "-c", probe, "probe", str(SCRIPTS / "project_runtime.sh")],
        env={**os.environ, "AIASK_FACTORY_PYTHON": sys.executable},
        text=True, capture_output=True, timeout=15,
    )
    assert "started" not in result.stdout and "project" in result.stderr


@pytest.mark.parametrize("script", [
    "probe_tdx_all", "probe_tdx_data_quality", "probe_tdx_deep", "probe_tdx_docs_full",
])
def test_tdx_probe_will_not_follow_output_directory_link(project, script):
    scripts = project / "runtime" / "probes"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "tdx").symlink_to(project.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="project"):
        load(f"data/probes/tdx/{script}")


def test_tdx_document_organizer_never_archives_outside_project(project):
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    docs = project / "docs/reference/tdx"
    docs.mkdir(parents=True)
    archive = project.parent / "other"
    archive.mkdir()
    (docs / "raw").symlink_to(archive, target_is_directory=True)
    original = docs / "sample.md"
    original.write_text("keep")
    uri = json.dumps((SCRIPTS / "data/probes/tdx/organize_tdx_quant_docs.mjs").as_uri())
    probe = "globalThis.fetch = () => { throw new Error('offline') }; await import(" + uri + ")"
    result = subprocess.run([node, "--input-type=module", "-e", probe], capture_output=True,
                            text=True, cwd=project.parent, timeout=10)
    assert result.returncode != 0 and "project" in result.stderr
    assert original.read_text() == "keep" and not list(archive.iterdir())
    assert not (project.parent / "docs/reference/tdx").exists()


def test_windows_launcher_uses_validated_project_paths_before_writes(project):
    import re
    import subprocess

    code = (SCRIPTS / "ops/factories/start_supervisor_24h.ps1").read_text()
    assert "$env:LOCALAPPDATA" not in code and "$HOME" not in code
    # Rehearse the embedded Python preflight without invoking PowerShell or starting workers.
    preflight = re.search(r"\$PathProbe = @'\n(.*?)\n'@", code, re.S)
    assert preflight and preflight.start() < code.index("New-Item")
    cmd = [sys.executable, "-I", "-B", "-S", "-c", preflight.group(1), str(SCRIPTS)]
    valid = subprocess.run([*cmd, "reports", "trial"], text=True, capture_output=True, timeout=10)
    assert valid.returncode == 0, valid.stderr
    result = json.loads(valid.stdout)
    assert result["run_dir"] == str(project / "reports/trial")
    assert result["env"]["AIASK_SQLITE_PATH"] == str(project / "runtime/data/db/akshare_mcp.sqlite3")
    refused = subprocess.run([*cmd, "link", "trial"], text=True, capture_output=True, timeout=10)
    assert refused.returncode != 0 and "project" in refused.stderr


def test_prediction_backlog_supports_external_read_but_blocks_external_apply(project):
    outside = project.parent / "outside.sqlite3"
    with closing(sqlite3.connect(outside)) as db:
        db.execute("CREATE TABLE sample(n)")
    connect = load("ops/maintenance/check_prediction_outcome_backlog")["_connect"]
    with closing(connect(outside, readonly=True)) as db:
        assert db.execute("SELECT count(*) FROM sample").fetchone()[0] == 0
    with pytest.raises(ValueError, match="project"):
        connect(outside, readonly=False)
    with closing(sqlite3.connect(project / "inside.sqlite3")) as db:
        db.execute("CREATE TABLE t(n)")
    with closing(connect(Path("inside.sqlite3"), readonly=False)) as db:
        db.execute("INSERT INTO t VALUES (42)")
        assert db.execute("SELECT n FROM t").fetchone()[0] == 42


def test_launchd_rejects_project_override_outside_active_tree(project):
    render = runpy.run_path(str(ROOT / "deploy/launchd/render.py"))["render"]
    other = project.parent / "elsewhere"
    for script in ("packages/strategy-factory/src/strategy_factory/cli/supervisor.py", "scripts/ops/run_sidecars.py"):
        path = other / script
        path.parent.mkdir(parents=True)
        path.touch()
    with pytest.raises(ValueError, match="project"):
        render(other, Path(sys.executable), other / "runtime", other / "launchd")
    assert not (other / "launchd").exists()
