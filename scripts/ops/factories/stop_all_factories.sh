#!/bin/bash
# Stop this checkout's factory supervisor before its workers and quality session.
set -eu

SCRIPT_DIR="$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "${AIASK_PROJECT_ROOT:-$SCRIPT_DIR/../../..}" || exit 1
export AIASK_PROJECT_ROOT="$PWD"
source "$SCRIPT_DIR/../../project_runtime.sh" --check-paths \
    logs/factory_24h.pid logs/monitor_24h.pid run/aiask-supervisor.pid || exit 1

# A PID file is only a cleanup hint. Never use its contents to choose a target.
cleanup_factory_pid() {
    local role="$1" pid="$2" relative file
    case "$role" in
        supervisor) relative=run/aiask-supervisor.pid ;;
        session) relative=logs/factory_24h.pid ;;
        monitor) relative=logs/monitor_24h.pid ;;
        *) return 0 ;;
    esac
    file="$(aiask_runtime_path "$relative")" || return 1
    if [ -f "$file" ] && [ "$(cat "$file")" = "$pid" ]; then
        rm -f -- "$file"
    fi
}

stop_owned_factory() {
    local role="$1" pid="$2" started="$3" current count=0
    local identity="$1 $2 $3"
    current="$(aiask_factory_processes "$pid")" || return 1
    [ "$current" = "$identity" ] || return 0
    printf 'Stopping %s (PID %s)\n' "$role" "$pid"
    kill -TERM "$pid" 2>/dev/null || true
    while [ "$count" -lt 10 ] && kill -0 "$pid" 2>/dev/null; do
        sleep 1
        count=$((count + 1))
    done
    current="$(aiask_factory_processes "$pid")" || return 1
    if [ "$current" = "$identity" ]; then
        kill -KILL "$pid" 2>/dev/null || true
        sleep 1
        current="$(aiask_factory_processes "$pid")" || return 1
    fi
    if [ "$current" = "$identity" ]; then
        echo "Could not stop $role (PID $pid)" >&2
        return 1
    fi
    if [ -z "$current" ]; then
        cleanup_factory_pid "$role" "$pid"
    fi
}

targets="$(aiask_factory_processes)" || exit 1
while read -r role pid started; do
    [ -n "$pid" ] || continue
    stop_owned_factory "$role" "$pid" "$started"
done <<< "$targets"

remaining="$(aiask_factory_processes)" || exit 1
if [ -n "$remaining" ]; then
    printf 'Factory processes still running in this project:\n%s\n' "$remaining" >&2
    exit 1
fi
echo "No matching factory processes remain in this project."
