# Source before writing logs, run state, cache files or databases.
# This file is also sourced by interactive bash and zsh sessions.
if [ -n "${ZSH_VERSION:-}" ]; then
    _aiask_source="${(%):-%x}"
else
    _aiask_source="${BASH_SOURCE[0]}"
fi
_aiask_scripts="$(CDPATH= cd -P -- "$(dirname -- "$_aiask_source")" && pwd -P)" || return 1
_aiask_paths_python="${AIASK_FACTORY_PYTHON:-${AIASK_VENV_PYTHON:-python3}}"

_aiask_setup_exports() {
    # A plain source inherits the caller's arguments. Only forward paths
    # explicitly declared by a launcher for preflight before creating TMPDIR.
    if [ "${1:-}" = "--check-paths" ]; then shift; else set --; fi
    "$_aiask_paths_python" -B -I -S -c '
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from _integration_paths import aiask_root, checkout_sources, managed_runtime_environment, runtime_temp_dir, shell_runtime_path
env = managed_runtime_environment()
env["AIASK_PROJECT_ROOT"] = str(aiask_root())
checkout = Path(sys.argv[1]).parent
if aiask_root() != checkout and checkout_sources(aiask_root()):
    raise ValueError("AIASK_PROJECT_ROOT selects a different source checkout")
env["PYTHONPATH"] = os.pathsep.join(checkout_sources(checkout))
if any("\n" in value or "\r" in value for value in env.values()):
    raise ValueError("AIASK project paths must not contain line breaks")
for path in sys.argv[2:]:
    target = shell_runtime_path(path)
    if target.exists() and target.is_dir() != path.endswith("/"):
        raise ValueError(f"Unexpected project runtime path type: {target}")
runtime_temp_dir()
for key, value in env.items():
    print(f"{key}={value}")
' "$_aiask_scripts" "$@"
}
_aiask_exports="$(_aiask_setup_exports "$@")" || return 1
while IFS= read -r _aiask_entry; do
    export "$_aiask_entry" || return 1
done <<< "$_aiask_exports"
unset _aiask_exports _aiask_entry _aiask_source
unset -f _aiask_setup_exports

aiask_runtime_path() {
    "$_aiask_paths_python" -B -I -S -c '
import sys
sys.path.insert(0, sys.argv[1])
from _integration_paths import shell_runtime_path
print(shell_runtime_path(*sys.argv[2:]))
' "$_aiask_scripts" "$@"
}

aiask_factory_processes() {
    "$_aiask_paths_python" -B -I -S -c '
import sys
sys.path.insert(0, sys.argv[1])
from _integration_paths import factory_processes
for row in factory_processes(*sys.argv[2:]):
    print(*row)
' "$_aiask_scripts" "$@"
}
