"""CI must retain counts even after a failed or incomplete test job."""

from pathlib import Path
import subprocess
import sys
import json

RUN = Path(__file__).with_name("run_suite.py")


def exercise(tmp_path, source, target="agent"):
    pkg = tmp_path / "packages" / target
    (pkg / "tests").mkdir(parents=True)
    (pkg / "tests" / "test_sample.py").write_text(source)
    result = subprocess.run(
        [sys.executable, str(RUN), target],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    file = tmp_path / "suite-result.json"
    assert file.is_file(), result.stderr[-400:]
    summary = json.loads(file.read_text())
    assert "synthetic-detail" not in file.read_text()
    assert summary["package"] == target and summary["exit_code"] == result.returncode
    return summary


def test_pass_and_skip(tmp_path):
    result = exercise(
        tmp_path,
        """import pytest
def test_one(): pass
def test_two(): pytest.skip('synthetic-detail')""",
    )
    assert result["exit_code"] == 0
    assert result["suites"]["agent"] == dict(
        tests=2, passed=1, failures=0, skipped=1, errors=0
    )


def test_failure_preserves_exit_and_counts(tmp_path):
    result = exercise(tmp_path, "def test_one(): assert False, 'synthetic-detail'")
    assert result["exit_code"] == 1 and result["suites"]["agent"]["failures"] == 1


def test_missing_import_order_reports_block_success(tmp_path):
    (tmp_path / "Makefile").write_text("test-order: ; @true")
    result = exercise(tmp_path, "", "order")
    assert result["exit_code"] != 0 and result["test_exit_code"] == 0
    assert result["missing"] == ["forward", "reverse"]


def test_ci_requires_complete_probes(tmp_path):
    # A diagnostic-only run can return zero while executing a partial inventory.
    testdir = tmp_path / "packages/strategy-factory/tests/phase_zero"
    testdir.mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (testdir / "probes.py").write_text("def test_D05_capacity(): pass\n")
    run = subprocess.run(
        [sys.executable, str(RUN), "probes"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    result = json.loads((tmp_path / "suite-result.json").read_text())
    assert result["test_exit_code"] == 0 and result["suites"]["probes"]["passed"] == 1
    assert result["exit_code"] == run.returncode != 0
    assert result["diagnostics"] == {
        "gate": "blocked",
        "error": "invalid_diagnostic_report",
    }
