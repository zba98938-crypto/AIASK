# Source before writing logs, run state, cache files or databases.
# Resolve each path with the same stdlib-only code as the Python launchers.
_aiask_paths_python="${AIASK_FACTORY_PYTHON:-${AIASK_VENV_PYTHON:-python3}}"
_aiask_path() {
    "$_aiask_paths_python" -B -I -S -c '
import sys
sys.path.insert(0, sys.argv[1])
import _integration_paths as paths
print(getattr(paths, sys.argv[2])())
' "$AIASK_PROJECT_ROOT/scripts" "$1"
}
AIASK_RUNTIME_HOME="$(_aiask_path runtime_home)" || exit 1
export AIASK_RUNTIME_HOME
AIASK_SQLITE_PATH="$(_aiask_path default_sqlite_path)" || exit 1
export AIASK_SQLITE_PATH
export AKSHARE_MCP_SQLITE_PATH="$AIASK_SQLITE_PATH"
TMPDIR="$(_aiask_path runtime_temp_dir)" || exit 1
export TMPDIR TMP="$TMPDIR" TEMP="$TMPDIR"
export PYTHONDONTWRITEBYTECODE=1
export XDG_CACHE_HOME="$AIASK_RUNTIME_HOME/cache"
export PIP_CACHE_DIR="$XDG_CACHE_HOME/pip"
export MPLCONFIGDIR="$XDG_CACHE_HOME/matplotlib"
export NUMBA_CACHE_DIR="$XDG_CACHE_HOME/numba"
export PYTHONPATH="$(printf '%s:' "$AIASK_PROJECT_ROOT"/packages/*/src)"
export PYTHONPATH="${PYTHONPATH%:}"
unset -f _aiask_path
unset _aiask_paths_python
