"""Project-owned artifacts never depend on the supervisor's working directory."""
from pathlib import Path

import pytest

from strategy_factory.api.runner_result import RESULT_PATH_ENV, write_runner_result
from strategy_factory.application.factory_task_board import FactoryTaskBoard
from strategy_factory.cli import run_strategy_factory_quality_session as quality, supervisor
from strategy_factory.cli._quality_session_common import _write_json
from strategy_factory.infrastructure.holdout_seals import open_seal_writer


@pytest.fixture
def project_root(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIASK_PROJECT_ROOT", str(root))
    monkeypatch.setenv("AIASK_RUNTIME_HOME", "storage")
    monkeypatch.setenv("HOME", str(root / "home"))
    return root


def test_factory_results_and_task_board_follow_project_root(project_root, monkeypatch):
    monkeypatch.setenv(RESULT_PATH_ENV, "result.json")
    write_runner_result("incubation", {"status": "partial"})
    assert (project_root / "result.json").is_file()
    assert not (project_root.parent / "result.json").exists()
    board = FactoryTaskBoard("work/tasks.sqlite")
    task = board.create_task(task_type="research", title="local")
    assert board.get_task(task["task_id"])["title"] == "local"
    assert (project_root / "work/tasks.sqlite").is_file()


def test_factory_artifacts_refuse_outside_paths(project_root, monkeypatch):
    outer = project_root.parent
    monkeypatch.setenv(RESULT_PATH_ENV, str(outer / "result.json"))
    with pytest.raises(ValueError):
        write_runner_result("factor_mining", {})
    with pytest.raises(ValueError):
        FactoryTaskBoard(outer / "tasks.sqlite")
    with pytest.raises(ValueError):
        open_seal_writer(outer / "evidence.sqlite").close()
    with pytest.raises(ValueError):
        quality._resolve_report_path(str(outer / "report.md"))
    assert not list(outer.glob("*.sqlite"))
    assert not (outer / "result.json").exists()


def test_quality_and_supervisor_validate_leaf_files(project_root):
    assert quality._resolve_report_path("reports/daily.md") == project_root / "reports/daily.md"
    for token in ("..", ".", "../other", "/absolute", "a/b", "   "):
        with pytest.raises(ValueError):
            quality._resolve_logs_dir(token)
    log_dir = project_root / "logs"
    log_dir.mkdir()
    supervisor._write_execution_record(Path("logs"), "started", pid=23)
    assert '"pid": 23' in (log_dir / "execution_records.jsonl").read_text()
    (log_dir / "execution_records.jsonl").unlink()
    for name in ("execution_records.jsonl", "state.json"):
        (log_dir / name).symlink_to(project_root.parent / "unowned")
    with pytest.raises(ValueError):
        supervisor._write_execution_record(log_dir, "stopped")
    with pytest.raises(ValueError):
        _write_json(log_dir / "state.json", {})
    assert not (project_root.parent / "unowned").exists()


def test_quality_creates_default_report_parent(project_root, monkeypatch):
    report = quality._resolve_report_path(None)
    state = project_root / "logs/state.json"
    monkeypatch.setattr(quality, "_render_report", lambda _: "# Results")
    from types import SimpleNamespace
    quality._persist_state({}, SimpleNamespace(state_json=state, report_md=report))
    assert state.is_file()
    assert report.parent == project_root / "storage/reports"
    assert report.read_text() == "# Results"


def test_calendar_research_outputs_are_scoped_and_exports_resolve(project_root):
    from strategy_factory.application import futures_calendar_research as calendar

    assert all(hasattr(calendar, name) for name in calendar.__all__)
    assert calendar._ensure_output_dir(Path("calendar")) == project_root / "calendar"
    (project_root / "escape").symlink_to(project_root.parent, target_is_directory=True)
    with pytest.raises(ValueError):
        calendar._ensure_output_dir(project_root / "escape" / "output")
