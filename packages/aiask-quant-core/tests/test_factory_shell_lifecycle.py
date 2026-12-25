"""Run copied shell launchers against isolated paths and a simulated process table."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
START = "scripts/ops/factories/start_quality_session_24h.sh"
STOP = "scripts/ops/factories/stop_all_factories.sh"
RUNBOOK = "scripts/legacy/runbooks/runbook_catch_up_2026_10_26.sh"
SOURCE = "scripts/project_runtime.sh"


def executable(path, body):
    path.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
    path.chmod(0o700)


@pytest.fixture
def launcher(tmp_path):
    project = tmp_path / "研究项目 & scripts"
    runtime = project / "runtime"
    runtime.mkdir(parents=True)
    for name in (
        START, STOP, SOURCE, RUNBOOK, "scripts/_integration_paths.py",
        "packages/aiask-quant-core/src/aiask_quant_core/runtime_paths.py",
    ):
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    for name in ("monitoring/monitor_strategy_factory_rounds.py",):
        target = project / "scripts" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()

    tools = tmp_path / "stubs"
    tools.mkdir()
    operations = tmp_path / "operations"
    operations.touch()
    processes = tmp_path / "processes"
    processes.mkdir()
    executable(tools / "date", "echo 20261223_0900")
    executable(tools / "sleep", "exit 0")
    executable(tools / "nohup", 'echo "nohup $*" >> "$OPERATIONS"')
    executable(tools / "python", r'''
if [[ "$1" == -B && "$2" == -I && "$3" == -S ]]; then
    exec "$ISOLATED_PYTHON" "$@"
fi
if [[ "$1" == -m && "$2" == strategy_factory.cli.run_strategy_factory_quality_session && "$3" == --help ]]; then exit 0; fi
echo "command $*" >> "$OPERATIONS"
case "$1" in
    -c) echo "$AIASK_SQLITE_PATH" ;;
    scripts/diagnostics/check_score85_progress.py) echo "fake progress" ;;
    *) exit 19 ;;
esac
''')
    executable(tools / "ps", r'''
for record in "$PROCESSES"/*.cmd; do
    [ -f "$record" ] || continue
    pid="${record##*/}"
    echo "${pid%.cmd} $(cat "$record")"
done
''')
    executable(tools / "lsof", r'''
while [ "$#" -gt 0 ]; do
    if [ "$1" = -p ]; then
        printf 'n%s\n' "$(cat "$PROCESSES/$2.cwd")"
        exit 0
    fi
    shift
done
exit 1
''')
    executable(tools / "kill", r'''
if [ "$1" = "-0" ]; then
    [ -f "$PROCESSES/$2.cmd" ] || [ ! -e "$PROCESSES/$2.cwd" ]
    exit
fi
echo "signal $*" >> "$OPERATIONS"
if [ -f "$PROCESSES/$2.next" ]; then
    mv "$PROCESSES/$2.next" "$PROCESSES/$2.cmd"
else
    rm -f "$PROCESSES/$2.cmd"
fi
''')
    profile = tools / "bashenv"
    profile.write_text('kill() { "$STUBS/kill" "$@"; }\n')
    env = {
        **os.environ,
        "ISOLATED_PYTHON": sys.executable,
        "STUBS": str(tools),
        "PROCESSES": str(processes),
        "OPERATIONS": str(operations),
        "AIASK_RUNTIME_HOME": "runtime",
        "AIASK_FACTORY_PYTHON": str(tools / "python"),
        "BASH_ENV": str(profile),
        "PATH": f"{tools}:/usr/bin:/bin",
    }
    for name in ("AIASK_SQLITE_PATH", "AKSHARE_MCP_SQLITE_PATH", "AIASK_PROJECT_ROOT"):
        env.pop(name, None)

    def launch(script, *, shell="/bin/bash", probe=None, **updates):
        cmd = [shell, str(project / script)]
        if probe:
            cmd = [shell, "-c", probe, "probe", str(project / script)]
        return subprocess.run(
            cmd, env={**env, **updates}, cwd=tmp_path, text=True, timeout=20,
            stdin=subprocess.DEVNULL, capture_output=True,
        )

    return project, runtime, operations, processes, launch


@pytest.mark.parametrize("shell", ["/bin/bash", "/bin/zsh"])
@pytest.mark.parametrize("explicit", [True, False])
def test_sourcing_with_strict_shell_options_from_sibling(launcher, shell, explicit):
    if not Path(shell).exists():
        pytest.skip(f"missing {shell}")
    project, runtime, _, _, launch = launcher
    updates = {"AIASK_PROJECT_ROOT": str(project)} if explicit else {}
    probe = 'set -eu; source "$1"; printf "%s\\n" "$AIASK_PROJECT_ROOT" "$PYTHONPATH" "$TMPDIR"; aiask_runtime_path run'
    check = launch(SOURCE, shell=shell, probe=probe, **updates)
    assert check.returncode == 0, check.stderr
    assert check.stdout.splitlines() == [
        str(project), str(project / "packages/aiask-quant-core/src"), str(runtime / "tmp"), str(runtime / "run")
    ]
    refused = launch(
        SOURCE, shell=shell, probe='set -eu; if source "$1"; then exit 99; fi; echo survived',
        AIASK_RUNTIME_HOME="../external", **updates,
    )
    assert refused.returncode == 0 and refused.stdout.strip() == "survived"


@pytest.mark.parametrize("script,relative", [
    (START, "logs"), (START, "logs/factory_24h.pid"), (START, "logs/monitor_24h.pid"),
    (START, "logs/factory_24h_prod_20261223_0900.log"), (START, "logs/monitor_24h_prod_20261223_0900.log"),
    (STOP, "logs"), (STOP, "logs/factory_24h.pid"), (STOP, "logs/monitor_24h.pid"),
    (STOP, "run/aiask-supervisor.pid"),
    (RUNBOOK, "run"), (RUNBOOK, "run/aiask-supervisor.pid"), (RUNBOOK, "run/sidecars.pid"),
    (RUNBOOK, "run/aiask-sidecars.log"), (RUNBOOK, "run/aiask-daily-sync.json"),
])
def test_escaping_output_blocks_before_any_work(launcher, script, relative):
    project, runtime, operations, _, launch = launcher
    outside = project.parent / "sibling"
    outside.mkdir()
    link = runtime / relative
    link.parent.mkdir(exist_ok=True)
    directory = relative in {"logs", "run"}
    target = outside if directory else outside / "target"
    link.symlink_to(target, target_is_directory=directory)
    if not directory:
        target.write_text("original")
    (outside / "factory_24h.pid").write_text("9000123")
    (outside / "unrelated.pid").write_text("keep")
    expected = {file: file.read_bytes() for file in outside.iterdir()}
    check = launch(script)
    assert check.returncode != 0, check.stdout
    assert not operations.read_text(), check.stderr
    assert {file: file.read_bytes() for file in outside.iterdir()} == expected
    assert link.is_symlink()


def add_process(records, pid, cwd, command):
    (records / f"{pid}.cmd").write_text(f"Tue Dec 22 09:00:00 2026 {command}")
    (records / f"{pid}.cwd").write_text(str(cwd))


def test_stop_uses_ownership_and_process_identity_before_signals_or_pid_cleanup(launcher):
    project, runtime, operations, records, launch = launcher
    logs, run = runtime / "logs", runtime / "run"
    logs.mkdir()
    run.mkdir()
    (logs / "factory_24h.pid").write_text("9000006")
    (logs / "monitor_24h.pid").write_text("9000005")
    (run / "aiask-supervisor.pid").write_text("9000008")
    (logs / "other.pid").write_text("9000003")
    add_process(records, 9000001, project, "python -u -m strategy_factory.cli.run_market_event_ingest")
    add_process(records, 9000002, project.parent, "python -m strategy_factory.cli.supervisor")
    add_process(records, 9000003, project, "python -c print('run_strategy_factory')")
    add_process(records, 9000004, project, "python /sibling/scripts/monitoring/monitor_strategy_factory_rounds.py")
    add_process(records, 9000005, project, "python -u scripts/monitoring/monitor_strategy_factory_rounds.py")
    add_process(records, 9000006, project, "python unrelated.py")
    add_process(records, 9000007, project, "python -m strategy_factory.cli.run_signal_tracker --daemon")
    add_process(records, 9000008, project, "python -B -m strategy_factory.cli.supervisor")
    check = launch(STOP)
    assert check.returncode == 0, check.stderr
    signals = operations.read_text().splitlines()
    assert not any("9000007" in signal for signal in signals)
    assert signals[0] == "signal -TERM 9000008"
    assert sorted(signals[1:]) == [f"signal -TERM {pid}" for pid in (9000001, 9000005)]
    assert (logs / "other.pid").read_text() == "9000003"
    assert (logs / "factory_24h.pid").read_text() == "9000006"
    assert not (logs / "monitor_24h.pid").exists()
    assert not (run / "aiask-supervisor.pid").exists()


def test_reused_pid_is_never_force_killed(launcher):
    project, _, operations, records, launch = launcher
    command = "python -m strategy_factory.cli.run_strategy_factory"
    add_process(records, 9000010, project, command)
    (records / "9000010.next").write_text(f"Wed Dec 23 09:00:00 2026 {command}")
    check = launch(STOP)
    assert check.returncode != 0
    assert operations.read_text().splitlines() == ["signal -TERM 9000010"]


def test_catch_up_uses_a_unique_writable_probe(launcher):
    _, runtime, operations, _, launch = launcher
    directory = runtime / "data/db"
    directory.mkdir(parents=True)
    probe = directory / ".probe"
    probe.write_text("keep this file")
    check = launch(RUNBOOK)
    assert check.returncode != 0 and "daily sync exited" in check.stdout
    assert "command -m akshare_mcp.cli.free_data_daily_sync" in operations.read_text()
    assert list(directory.iterdir()) == [probe] and probe.read_text() == "keep this file"


def test_quality_launcher_writes_only_its_own_logs_and_pids(launcher):
    project, runtime, operations, records, launch = launcher
    add_process(records, 9000040, project.parent, "python -m strategy_factory.cli.run_strategy_factory_quality_session")
    check = launch(START)
    assert check.returncode == 0, check.stdout + check.stderr
    assert "四工厂" not in check.stdout
    assert "质量会话" in check.stdout and "轮次监控" in check.stdout
    assert operations.read_text().count("nohup ") == 2
    logs = runtime / "logs"
    for name in ("factory", "monitor"):
        assert (logs / f"{name}_24h.pid").read_text().strip().isdecimal()
        assert (logs / f"{name}_24h_prod_20261223_0900.log").is_file()


@pytest.mark.parametrize("script", [START, STOP, RUNBOOK])
def test_launcher_rejects_a_failing_environment_helper_without_running_business_commands(launcher, script):
    _, runtime, operations, _, launch = launcher
    check = launch(script, AIASK_RUNTIME_HOME="../external")
    assert check.returncode != 0
    assert not operations.read_text() and not list(runtime.iterdir())


def test_linked_directory_inside_runtime_cannot_redirect_pid_cleanup(launcher):
    project, runtime, operations, records, launch = launcher
    elsewhere = runtime / "unrelated"
    elsewhere.mkdir()
    (runtime / "logs").symlink_to(elsewhere, target_is_directory=True)
    (elsewhere / "monitor_24h.pid").write_text("9000050")
    add_process(records, 9000050, project, "python scripts/monitoring/monitor_strategy_factory_rounds.py")
    check = launch(STOP)
    assert check.returncode != 0 and not operations.read_text()
    assert (elsewhere / "monitor_24h.pid").read_text() == "9000050"


def test_stop_recognizes_existing_spaced_python_path_only_as_the_entrypoint(launcher):
    project, _, operations, records, launch = launcher
    python = project / ".aiask-local/envs/installed python/bin/python3.13"
    python.parent.mkdir(parents=True)
    executable(python, "exit 23")
    cmd = f"{python} -u -m strategy_factory.cli.supervisor"
    add_process(records, 9000120, project, cmd)
    add_process(records, 9000121, project.parent, cmd)
    add_process(records, 9000122, project, f"/bin/echo {cmd}")
    add_process(records, 9000123, project, f"{python} -c print(123) {cmd}")
    add_process(records, 9000124, project, f"{python}.not-python -m strategy_factory.cli.supervisor")
    check = launch(STOP)
    assert check.returncode == 0, check.stderr
    assert operations.read_text().splitlines() == ["signal -TERM 9000120"]
