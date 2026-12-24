"""Interpreter discovery and shared project-local storage for source launchers."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
import logging

logger = logging.getLogger(__name__)


#: Environment variable naming the conda environment that carries the AIASK
#: packages. AIASK is a conda project: the supported way to hold the runtime
#: dependencies is a conda env, not a hand-built virtualenv.
CONDA_ENV_ENV_VAR = "AIASK_CONDA_ENV"
DEFAULT_CONDA_ENV = "aiask"


def aiask_root() -> Path:
    """Return the copied AIASK integration root."""

    override = os.getenv("AIASK_PROJECT_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    # scripts/_integration_paths.py -> <aiask root>. This tree is standalone;
    # it used to be nested at <repo>/integrations/aiask.
    return Path(__file__).resolve().parents[1]


def inject_source_paths(root: Path) -> list[str]:
    """Select one source checkout for both this interpreter and -m children."""
    sources = [
        str(path) for name in (
            "aiask-quant-core", "strategy-factory", "akshare-mcp", "data-mcp",
            "finance-mcp-servers", "aiask-skills", "reference-host", "agent",
        )
        if (path := root / "packages" / name / "src").is_dir()
    ]
    if sources:
        sys.path[:] = [*sources, *(path for path in sys.path if path not in sources)]
        inherited = filter(None, os.getenv("PYTHONPATH", "").split(os.pathsep))
        os.environ["PYTHONPATH"] = os.pathsep.join(dict.fromkeys([*sources, *inherited]))
    return sources


def _load_runtime_paths():
    # A host can start this wrapper with bare Python. Never consult a different
    # editable checkout or import the rest of the package before handoff.
    path = Path(__file__).resolve().parents[1] / "packages/aiask-quant-core/src/aiask_quant_core/runtime_paths.py"
    spec = importlib.util.spec_from_file_location("_aiask_launcher_paths", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"AIASK runtime paths unavailable: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_paths = _load_runtime_paths()
runtime_home = _paths.runtime_home
runtime_path = _paths.runtime_path
runtime_temp_dir = _paths.runtime_temp_dir
default_sqlite_path = _paths.resolve_sqlite_path
default_task_board_path = _paths.resolve_task_board_path
resolve_sqlite_path_with_source = _paths.resolve_sqlite_path_with_source
resolve_task_board_path_with_source = _paths.resolve_task_board_path_with_source
project_path = _paths.project_path
project_database_path = _paths.project_database_path
project_directory = _paths.project_directory


def default_venv_dir() -> Path:
    """Return the single canonical isolated-venv location."""

    return runtime_path("venv")


def default_venv_python() -> Path:
    """Return the canonical isolated-venv entrypoint, without resolving symlinks.

    This is the *path that would be used if an isolated venv existed*. It is not
    an interpreter lookup: use :func:`resolve_python_interpreter` to find the
    interpreter AIASK should actually run under.
    """

    if os.name == "nt":
        return default_venv_dir() / "Scripts" / "python.exe"
    return default_venv_dir() / "bin" / "python"


def conda_env_name() -> str:
    """Return the name of the conda environment holding the AIASK packages."""

    return str(os.getenv(CONDA_ENV_ENV_VAR) or "").strip() or DEFAULT_CONDA_ENV


def _env_dirs(env_root: Path) -> tuple[str, str]:
    if os.name == "nt":
        return ("Scripts", "python.exe")
    return ("bin", "python")


def _conda_env_roots(name: str) -> list[Path]:
    """Return candidate directories for the conda env ``name``, best first.

    Four independent sources are consulted because a conda install can be
    activated, ad-hoc, or only known to conda's own registry. The order matters:
    the currently activated env is the strongest signal, then ``$CONDA_EXE``,
    then the registry, then the conventional install locations.
    """

    roots: list[Path] = []

    active = str(os.getenv("CONDA_PREFIX") or "").strip()
    if active:
        active_path = Path(active).expanduser()
        # Only trust the activated env when it *is* the AIASK env. Otherwise
        # `base` or an unrelated env would win purely for being active.
        if active_path.name == name:
            roots.append(active_path)

    conda_exe = str(os.getenv("CONDA_EXE") or "").strip()
    if conda_exe:
        roots.append(Path(conda_exe).expanduser().parent.parent / "envs" / name)

    registry = Path.home() / ".conda" / "environments.txt"
    if registry.is_file():
        try:
            for line in registry.read_text(encoding="utf-8", errors="replace").splitlines():
                candidate = line.strip()
                if candidate and Path(candidate).name == name:
                    roots.append(Path(candidate))
        except OSError as _swallowed:
            # An unreadable registry only costs us this one source; the
            # conventional locations below are still tried.
            logger.warning("scripts/_integration_paths.py:115: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            pass

    for base in (
        "~/miniconda3",
        "~/anaconda3",
        "~/miniforge3",
        "/opt/miniconda3",
        "/opt/anaconda3",
        "/usr/local/miniconda3",
        "/usr/local/anaconda3",
    ):
        roots.append(Path(base).expanduser() / "envs" / name)

    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root)
        if key in seen:
            continue
        seen.add(key)
        unique.append(root)
    return unique


def conda_env_python(name: str | None = None) -> Path | None:
    """Return the interpreter of the named conda env, or ``None`` when absent."""

    env_name = str(name or conda_env_name()).strip() or DEFAULT_CONDA_ENV
    for env_root in _conda_env_roots(env_name):
        candidate = env_root.joinpath(*_env_dirs(env_root))
        if candidate.exists():
            return candidate
    return None


def resolve_python_interpreter() -> tuple[Path, str]:
    """Return the AIASK interpreter and the rule that selected it.

    Precedence, highest first:

    1. ``AIASK_VENV_PYTHON`` — an explicit operator override always wins.
    2. ``<runtime_home>/venv`` — a real isolated venv, when one exists.
    3. the conda env named by ``AIASK_CONDA_ENV`` (default ``aiask``).
    4. the canonical runtime-home venv path, which may not exist. Callers report
       that as missing instead of quietly running under an arbitrary Python.
    """

    configured = str(os.getenv("AIASK_VENV_PYTHON") or "").strip()
    if configured:
        return Path(configured).expanduser(), "AIASK_VENV_PYTHON"

    isolated = default_venv_python()
    if isolated.exists():
        return isolated, "AIASK_RUNTIME_HOME venv"

    conda_python = conda_env_python()
    if conda_python is not None:
        return conda_python, f"conda:{conda_env_name()}"

    return isolated, "AIASK_RUNTIME_HOME venv"


def managed_runtime_environment() -> dict[str, str]:
    """Check all launcher-controlled paths before passing them to a child."""
    database = str(default_sqlite_path())
    temp = str(runtime_path("tmp"))
    env = {
        "AIASK_RUNTIME_HOME": str(runtime_home()),
        "AIASK_SQLITE_PATH": database,
        "AKSHARE_MCP_SQLITE_PATH": database,
        "TMPDIR": temp, "TEMP": temp, "TMP": temp,
        "PYTHONDONTWRITEBYTECODE": "1",
        "XDG_CACHE_HOME": str(runtime_path("cache")),
        "PIP_CACHE_DIR": str(runtime_path("cache", "pip")),
        "UV_CACHE_DIR": str(runtime_path("cache", "uv")),
        "MPLCONFIGDIR": str(runtime_path("cache", "matplotlib")),
        "NUMBA_CACHE_DIR": str(runtime_path("cache", "numba")),
    }
    if any("\n" in value or "\r" in value for value in env.values()):
        raise ValueError("AIASK project paths must not contain line breaks")
    return env


def managed_child_environment() -> dict[str, str]:
    env = managed_runtime_environment()
    ensure_runtime_dirs()
    return {**os.environ, **env}


def ensure_runtime_dirs() -> None:
    """Create only the managed directories in this project."""

    for rel in ("data/db", "logs", "tmp", "cache"):
        _paths.runtime_path(rel).mkdir(parents=True, exist_ok=True, mode=0o700)


def shell_runtime_path(*parts: str) -> Path:
    """Check the exact paths the shell will open or unlink, including leaf links."""
    home = runtime_home()
    target = home.joinpath(*parts)
    resolved = runtime_path(*parts)
    if resolved != target or not resolved.is_relative_to(home):
        raise ValueError(f"Linked or escaped project runtime path: {target}")
    if target.is_file() and target.stat().st_nlink != 1:
        raise ValueError(f"Shared project runtime file: {target}")
    if target.exists() and not target.is_file() and not target.is_dir():
        raise ValueError(f"Invalid project runtime path: {target}")
    return resolved


_FACTORY_SCRIPTS = {
    "scripts/factories/run_all_factories.py": "supervisor",
    "scripts/factories/run_three_factories.py": "supervisor",
    "scripts/factories/run_strategy_factory_quality_session.py": "session",
    "scripts/monitoring/monitor_strategy_factory_rounds.py": "monitor",
    "scripts/factories/run_strategy_factory.py": "worker",
    "scripts/factories/run_factor_mining_factory.py": "worker",
    "scripts/factories/run_incubation_factory.py": "worker",
    "scripts/factories/run_signal_tracker.py": "worker",
    "scripts/factories/run_market_event_ingest.py": "worker",
}
_FACTORY_MODULES = {
    "strategy_factory.cli." + Path(script).stem: role
    for script, role in _FACTORY_SCRIPTS.items()
    if role in {"worker", "session"}
}
_FACTORY_MODULES["strategy_factory.cli.supervisor"] = "supervisor"


def _process_cwd(pid: str) -> Path | None:
    """Use macOS lsof or Linux procfs. Unknown ownership never authorizes a signal."""
    import subprocess

    try:
        listing = subprocess.run(
            ["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"],
            capture_output=True, text=True, timeout=5, errors="replace",
        )
        if listing.returncode == 0:
            return next((Path(line[1:]) for line in listing.stdout.splitlines() if line.startswith("n/")), None)
    except FileNotFoundError:
        try:
            return Path(os.readlink(f"/proc/{pid}/cwd"))
        except OSError:
            return None
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _factory_role(pid: str, command: str, root: Path) -> str | None:
    import re

    # Inspect the Python entry point, never arbitrary arguments or grep substrings.
    python = r"[Pp]ython(?:\d+(?:\.\d+)?)?"
    flags = r"(?: +-[BIOSsEu]+)* +(?P<entry>.+)"
    match = re.fullmatch(r"(?:\S*/)?" + python + flags, command)
    if not match and command.startswith("/"):
        # ps flattens argv. Match a spaced absolute prefix only when that exact
        # executable exists, never a Python command in another program's arguments.
        match = re.fullmatch(r"(/.+?/" + python + ")" + flags, command)
        if match:
            executable = Path(match[1])
            try:
                if not executable.is_file() or not os.access(executable, os.X_OK):
                    return None
            except OSError:
                return None
    if not match:
        return None
    entry = match["entry"]
    if entry.startswith("-m "):
        args = entry.split()
        role = _FACTORY_MODULES.get(args[1]) if len(args) > 1 else None
    else:
        for script, candidate in _FACTORY_SCRIPTS.items():
            absolute = str(root / script)
            if entry == absolute or entry.startswith(absolute + " "):
                return candidate
        role = _FACTORY_SCRIPTS.get(entry.partition(" ")[0].removeprefix("./"))
    return role if role and _process_cwd(pid) == root else None


def factory_processes(only_pid: str | None = None) -> list[tuple[str, str, str]]:
    """Return owned processes in shutdown order, including their start time for PID reuse checks."""
    import subprocess

    root = aiask_root()
    table = subprocess.run(
        ["ps", "-ww", "-axo", "pid=,lstart=,command="],
        capture_output=True, text=True, timeout=10, check=True, errors="replace",
    )
    rows = []
    for line in table.stdout.splitlines():
        parts = line.split(None, 6)
        if len(parts) != 7:
            continue
        pid, *started, command = parts
        if not pid.isdecimal() or int(pid) <= 1 or (only_pid and pid != only_pid):
            continue
        role = _factory_role(pid, command, root)
        if role:
            rows.append((role, pid, "_".join(started)))
    return sorted(rows, key=lambda row: row[0] != "supervisor")
