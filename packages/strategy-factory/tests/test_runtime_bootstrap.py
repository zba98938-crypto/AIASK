from __future__ import annotations

from pathlib import Path
import runpy
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]


def test_missing_runtime_modules_reports_unavailable_specs(monkeypatch):
    from strategy_factory import runtime_bootstrap as rb

    monkeypatch.setattr(
        rb.importlib.util,
        "find_spec",
        lambda name: None if name in {"numpy", "httpx"} else object(),
    )

    assert rb.missing_runtime_modules(("numpy", "pandas", "httpx")) == ["numpy", "httpx"]


def test_missing_runtime_distributions_reports_uninstalled_packages(monkeypatch):
    from strategy_factory import runtime_bootstrap as rb

    def _fake_distribution(name: str):
        if name == "strategy-factory":
            raise rb.importlib.metadata.PackageNotFoundError
        return object()

    monkeypatch.setattr(rb.importlib.metadata, "distribution", _fake_distribution)

    assert rb.missing_runtime_distributions(("strategy-factory", "aiask-quant-core")) == [
        "strategy-factory",
    ]


def test_direct_script_detection_skips_pytest_import_context(monkeypatch):
    from strategy_factory import runtime_bootstrap as rb

    monkeypatch.setattr(rb.sys, "argv", ["pytest", "packages/strategy-factory/tests/test_runtime_provider_boundary.py"])

    assert rb._is_direct_script_invocation(Path("C:/repo/scripts/other.py")) is False



@pytest.mark.parametrize("missing", ["numpy", "strategy-factory"])
def test_missing_runtime_fails_with_remediation_and_never_installs(monkeypatch, tmp_path, missing):
    from strategy_factory import runtime_bootstrap as rb

    runner = tmp_path / "entry.py"
    monkeypatch.setattr(sys, "argv", [str(runner), "--once"])
    monkeypatch.delenv("AIASK_FACTORY_PYTHON", raising=False)
    monkeypatch.delenv("AIASK_VENV_PYTHON", raising=False)
    monkeypatch.setattr(rb, "missing_runtime_modules", lambda names: [missing] if missing == "numpy" else [])
    monkeypatch.setattr(rb, "missing_runtime_distributions", lambda names: [] if missing == "numpy" else [missing])

    def unexpected(*args, **kwargs):
        pytest.fail("preflight may not install dependencies or invoke a package manager")

    monkeypatch.setattr(subprocess, "Popen", unexpected)
    monkeypatch.setattr(rb.os, "execv", unexpected)
    with pytest.raises(SystemExit) as exc:
        rb.ensure_factory_runtime(tmp_path, runner, argv=["--once"], uv_project="ignored")
    assert missing in str(exc.value) and sys.executable in str(exc.value)
    assert "AIASK_FACTORY_PYTHON" in str(exc.value) and "AIASK_VENV_PYTHON" in str(exc.value)
    assert not list(tmp_path.iterdir())


def test_legacy_runtime_preserves_argv_and_reexecs_only_requested_python(monkeypatch, tmp_path):
    from strategy_factory import runtime_bootstrap as rb

    runner = tmp_path / "entry.py"
    python = str(tmp_path / "chosen interpreter")
    args = ["--once", "--codes", "601288"]
    monkeypatch.setenv("AIASK_FACTORY_PYTHON", python)
    monkeypatch.setenv("AIASK_VENV_PYTHON", "unselected")
    monkeypatch.setattr(sys, "argv", [str(runner), *args])
    captured = []

    def execv(path, argv):
        captured.append((path, argv))
        raise SystemExit(0)

    monkeypatch.setattr(rb.os, "execv", execv)
    with pytest.raises(SystemExit) as exc:
        rb.ensure_factory_runtime(tmp_path, runner)
    assert exc.value.code == 0
    assert captured == [(python, [python, str(runner), *args])]


def test_standalone_preflight_requires_no_akshare_distribution(monkeypatch):
    from strategy_factory import runtime_bootstrap as rb

    seen = []

    def distribution(name):
        seen.append(name)
        if name not in {"strategy-factory", "aiask-quant-core"}:
            raise rb.importlib.metadata.PackageNotFoundError(name)
        return object()

    monkeypatch.setattr(rb.importlib.metadata, "distribution", distribution)
    assert rb.missing_runtime_distributions() == []
    assert seen == ["strategy-factory", "aiask-quant-core"]


def test_signal_tracker_runs_preflight_before_entering_a_cycle(monkeypatch):
    from strategy_factory.cli import _bootstrap, run_signal_tracker

    def absent():
        raise SystemExit("missing fake runtime")

    monkeypatch.setattr(_bootstrap, "require_runtime", absent)
    monkeypatch.setattr(run_signal_tracker, "_configure_stdio_utf8", lambda: None)
    monkeypatch.setattr(run_signal_tracker, "_build_runtime", lambda: pytest.fail("started before preflight"))
    with pytest.raises(SystemExit, match="missing fake runtime"):
        run_signal_tracker.main(["--once"])


@pytest.mark.parametrize("entry", [
    "run_factor_mining_factory", "run_incubation_factory", "run_market_event_ingest",
    "run_signal_tracker", "run_strategy_factory", "run_strategy_factory_quality_session",
])
def test_module_entrypoints_have_an_importable_main(entry):
    from importlib import import_module

    canonical = import_module(f"strategy_factory.cli.{entry}")
    assert callable(canonical.main)
    assert Path(canonical.__file__).is_relative_to(ROOT / "packages/strategy-factory/src")


def test_cli_logs_receive_live_location_fields(monkeypatch):
    import logging
    from strategy_factory.cli import _bootstrap

    settings = {}
    monkeypatch.setattr(logging, "basicConfig", lambda **kw: settings.update(kw))
    _bootstrap.configure_logging()
    record = logging.LogRecord("sample.worker", logging.WARNING, "/path/worker.py", 17, "invalid %s", ("input",), None)
    rendered = logging.Formatter(settings["format"]).format(record)
    assert "sample.worker" in rendered and "worker.py:17" in rendered and "invalid input" in rendered
