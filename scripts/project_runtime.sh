# Source before writing logs, run state, cache files or databases.
# Use the source checkout for imports even when state lives under a subproject.
_aiask_scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 1
_aiask_paths_python="${AIASK_FACTORY_PYTHON:-${AIASK_VENV_PYTHON:-python3}}"
aiask_runtime_path() {
    "$_aiask_paths_python" -B -I -S -c '
import sys
sys.path.insert(0, sys.argv[1])
from _integration_paths import runtime_path
print(runtime_path(*sys.argv[2:]))
' "$_aiask_scripts" "$@"
}
_aiask_exports="$("$_aiask_paths_python" -B -I -S -c '
import sys
sys.path.insert(0, sys.argv[1])
from _integration_paths import managed_runtime_environment, runtime_temp_dir
env = managed_runtime_environment()
runtime_temp_dir()
for key, value in env.items():
    print(f"{key}={value}")
' "$_aiask_scripts")" || exit 1
while IFS= read -r _aiask_entry; do
    export "$_aiask_entry"
done <<< "$_aiask_exports"
export PYTHONPATH="$(printf '%s:' "$AIASK_PROJECT_ROOT"/packages/*/src)"
export PYTHONPATH="${PYTHONPATH%:}"
unset _aiask_exports _aiask_entry
