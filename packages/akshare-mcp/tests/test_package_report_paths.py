"""Exercise the installed-package utilities from a separate working directory."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.fixture
def reports(tmp_path):
    project = tmp_path / "项目"
    project.mkdir()
    db = project / "行情 #100%20.db"
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('CREATE TABLE "a ""表" (n INTEGER, updated_at TEXT)')
        con.execute('INSERT INTO "a ""表" VALUES (0, "2026-11-10")')
        con.execute("CREATE TABLE sample (n INTEGER)")
    before = db.read_bytes()

    def invoke(name, *args, ok=True, **overrides):
        env = {
            **os.environ, "AIASK_PROJECT_ROOT": str(project),
            "AIASK_RUNTIME_HOME": "private", "AIASK_SQLITE_PATH": str(db),
            "AKSHARE_MCP_SQLITE_PATH": str(db),
            "AIASK_LOAD_PROJECT_ENV": "0", "AIASK_AGENT_LOAD_PROJECT_ENV": "0",
            **overrides,
        }
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / f"{name}.py"), *args],
            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30,
        )
        assert (result.returncode == 0) == ok, result.stderr
        assert db.read_bytes() == before
        return result.stdout + result.stderr

    return project, db, invoke


def test_quality_audit_and_table_export_resolve_defaults_at_the_project(reports):
    project, db, invoke = reports
    invoke("audit_data_quality")
    report = json.loads((project / "private/reports/data_quality_report.json").read_text())
    assert report["database"] == str(db)
    assert report["tables"]['a "表']["count"] == 1
    assert report["tables"]["sample"]["count"] == 0
    invoke("backup_db", "--tables", "sample")
    assert (project / "private/backups/tables/sample.jsonl").read_bytes() == b""
    assert list(project.parent.iterdir()) == [project]


def test_relative_targets_and_identifier_quoting(reports):
    project, db, invoke = reports
    invoke("audit_data_quality", "--sqlite-path", db.name, "--output", "审计/报告.json")
    assert (project / "审计/报告.json").is_file()
    if os.name == "nt":  # Double-quote is not a valid Windows filename.
        invoke("backup_db", "--tables", "sample", "--output-dir", "备份")
        assert (project / "备份/sample.jsonl").is_file()
        return
    invoke("backup_db", "--output-dir", "备份")
    assert json.loads((project / '备份/a "表.jsonl').read_text()) == {"n": 0, "updated_at": "2026-11-10"}
    assert list(project.parent.iterdir()) == [project]


@pytest.mark.parametrize(("name", "option", "filename"), [
    ("audit_data_quality", "--output", "audit.json"),
    ("backup_db", "--output-dir", "sample.jsonl"),
])
def test_missing_source_and_external_targets_leave_no_files(reports, name, option, filename):
    project, _, invoke = reports
    outside = project.parent / "outside"
    invoke(name, "--sqlite-path", "missing.db", ok=False)
    assert not (project / "missing.db").exists() and not (project / "private").exists()
    target = outside if name == "backup_db" else outside / filename
    invoke(name, option, str(target), ok=False)
    assert not outside.exists()
    (project / "outputs").mkdir()
    (project / "outputs" / filename).symlink_to(outside)
    invoke(name, option, "outputs" if name == "backup_db" else f"outputs/{filename}", ok=False)
    assert not outside.exists()


def test_backup_validates_all_names_before_opening_existing_outputs(reports):
    project, _, invoke = reports
    (project / "sample.jsonl").write_bytes(b"keep")
    invoke("backup_db", "--tables", "sample,missing", "--output-dir", ".", ok=False)
    assert (project / "sample.jsonl").read_bytes() == b"keep"
    invoke("backup_db", "--tables", "../unexpected", "--output-dir", ".", ok=False)
    assert not (project.parent / "unexpected.jsonl").exists()


def test_quality_report_must_not_replace_source_or_sidecar(reports):
    project, db, invoke = reports
    for suffix in ("", "-journal", "-shm", "-wal"):
        invoke("audit_data_quality", "--output", str(db) + suffix, ok=False)
    assert list(project.iterdir()) == [db]


def test_table_filenames_cannot_escape_the_selected_directory(reports):
    project, _, _ = reports
    db = project / "export.db"
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('CREATE TABLE "../shift" (n INTEGER)')
    invoke = reports[2]
    invoke("backup_db", "--sqlite-path", str(db), "--output-dir", "outputs", ok=False)
    assert not (project / "shift.jsonl").exists() and not (project / "outputs").exists()


def test_output_errors_preserve_previous_content_and_remove_partial_results(tmp_path):
    from aiask_quant_core.maintenance import atomic_text_output

    target = tmp_path / "previous.json"
    target.write_bytes(b"original")
    with pytest.raises(OSError, match="interrupted"):
        with atomic_text_output(target) as handle:
            handle.write("incomplete")
            raise OSError("interrupted")
    assert target.read_bytes() == b"original" and list(tmp_path.iterdir()) == [target]
