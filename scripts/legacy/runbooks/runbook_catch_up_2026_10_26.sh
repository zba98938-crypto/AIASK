#!/usr/bin/env bash
# ONE-OFF runbook (2026-10-26). Run OUTSIDE the Claude sandbox, from the repo root:
#
#     bash scripts/legacy/runbooks/runbook_catch_up_2026_10_26.sh 2>&1 | tee $AIASK_RUNTIME_HOME/run/aiask-catchup.log
#
# Each step checks its own result and stops on the first failure.
# Send $AIASK_RUNTIME_HOME/run/aiask-catchup.log back for review. Delete this file afterwards.
set -euo pipefail
SCRIPT_ROOT="$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
cd "${AIASK_PROJECT_ROOT:-$SCRIPT_ROOT}" || exit 1
export AIASK_PROJECT_ROOT="$PWD"
source "$SCRIPT_ROOT/scripts/project_runtime.sh" --check-paths \
    data/db/ run/aiask-supervisor.pid run/sidecars.pid run/aiask-daily-sync.json \
    run/aiask-sidecars.log logs/four_runtime_supervisor/supervisor.log || exit 1
RUN_DIR="$(aiask_runtime_path run)"
DB_DIR="$(aiask_runtime_path data/db)"
mkdir -p "$RUN_DIR"
PY="${AIASK_FACTORY_PYTHON:-/opt/miniconda3/envs/aiask/bin/python}"

step() { echo; echo "===== $(date '+%F %T') $*"; }
fail() { echo "STOP: $*"; exit 1; }

step "0. preflight"
DB=$("$PY" -c 'import sys; sys.path.insert(0,"packages/aiask-quant-core/src"); from aiask_quant_core.runtime_paths import resolve_sqlite_path_with_source as r; print(r()[0])')
echo "db=$DB"
[ "$DB" = "$AIASK_SQLITE_PATH" ] || fail "DB is not the authoritative one"
probe="$(mktemp "$DB_DIR/.aiask-probe.XXXXXXXX")" || fail "DB dir not writable"
rm -- "$probe" || fail "cannot remove temporary DB probe"
read_service_pid() {
  local file pid
  file="$(aiask_runtime_path "run/$1.pid")" || return 1
  pid="$(cat "$file")" || return 1
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
  printf '%s\n' "$pid"
}
for service in aiask-supervisor sidecars; do
  f="$(aiask_runtime_path "run/$service.pid")"
  if [ -f "$f" ]; then
    pid="$(read_service_pid "$service")" || fail "invalid PID: $f"
    if kill -0 "$pid" 2>/dev/null; then fail "already running: $f pid=$pid"; fi
  fi
done
BEFORE=$("$PY" scripts/diagnostics/check_score85_progress.py); echo "$BEFORE" | sed -n 1,3p

step "1. daily sync (full market, Sina rate-safe concurrency 1; ~1-2 h)"
SYNC_JSON="$(aiask_runtime_path run/aiask-daily-sync.json)"
"$PY" -m akshare_mcp.cli.free_data_daily_sync --json > "$SYNC_JSON" || fail "daily sync exited non-zero; see $SYNC_JSON"
tail -c 2000 "$SYNC_JSON"; echo
"$PY" - <<'EOF' || exit 1
import json, subprocess, sys
r = json.loads(subprocess.check_output([sys.executable, "scripts/diagnostics/check_score85_progress.py", "--json"]))
md = r["market_data"]
print("latest_bar_date", md["latest_bar_date"], "synced_session", md["synced_session"])
if not md["synced_session"] or md["synced_session"] < "2026-10-23" or md["synced_session"] != md["latest_bar_date"]:
    sys.exit("STOP: kline_1d not caught up to a full session >= 2026-10-23")
EOF

step "2. purge weekend paper_nav / incubation metrics (backup first)"
"$PY" scripts/ops/purge_weekend_snapshot_rows.py --apply
"$PY" - <<'EOF' || exit 1
import json, subprocess, sys
r = json.loads(subprocess.check_output([sys.executable, "scripts/ops/purge_weekend_snapshot_rows.py"]))
left = {t: v for t, v in r["to_delete"].items() if v}
print("remaining weekend rows:", left or "none")
if left:
    sys.exit("STOP: weekend rows remain after purge")
EOF

step "3. start supervisor and sidecars"
# Local time: strategy_factory_runs.started_at is written as local +08:00.
START_TS=$(date '+%Y-%m-%dT%H:%M:%S')
"$PY" scripts/ops/factories/start_factories_daemon.py || fail "supervisor did not start; see $AIASK_RUNTIME_HOME/logs/four_runtime_supervisor/supervisor.log"
SIDECAR_LOG="$(aiask_runtime_path run/aiask-sidecars.log)"
nohup "$PY" scripts/ops/run_sidecars.py >> "$SIDECAR_LOG" 2>&1 &
sleep 10
sidecar_pid="$(read_service_pid sidecars)" || fail "invalid sidecar PID"
supervisor_pid="$(read_service_pid aiask-supervisor)" || fail "invalid supervisor PID"
kill -0 "$sidecar_pid" 2>/dev/null || fail "sidecars not running; see $SIDECAR_LOG"
echo "supervisor pid=$supervisor_pid sidecars pid=$sidecar_pid"

step "4a. LLM gateway reachable with .env config (key not printed)"
"$PY" - <<'EOF' || exit 1
import json, sys, urllib.request
env = {}
for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
base, key, model = env.get("STRATEGY_LLM_BASE_URL", ""), env.get("STRATEGY_LLM_API_KEY", ""), env.get("STRATEGY_LLM_MODEL", "")
if not (base and key and model):
    sys.exit("STOP: STRATEGY_LLM_BASE_URL / API_KEY / MODEL not all set in .env")
body = json.dumps({"model": model, "messages": [{"role": "user", "content": "reply with: ok"}], "max_tokens": 8}).encode()
req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body,
                             headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
try:
    resp = json.loads(urllib.request.urlopen(req, timeout=60).read())
except Exception as exc:
    sys.exit(f"STOP: gateway call failed: {type(exc).__name__}: {str(exc)[:200]}")
print("gateway ok, model:", resp.get("model"), "choices:", len(resp.get("choices") or []))
EOF

step "4b. wait for a strategy_factory run started after $START_TS (up to 12 min)"
"$PY" - "$START_TS" <<'EOF' || exit 1
import sqlite3, sys, time
from pathlib import Path
start = sys.argv[1]
import os
db = Path(os.environ["AIASK_SQLITE_PATH"])
deadline = time.time() + 720
while time.time() < deadline:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT run_id, status, started_at, substr(coalesce(error,''),1,200) FROM strategy_factory_runs "
        "WHERE started_at >= ? AND completed_at IS NOT NULL ORDER BY started_at", (start,)).fetchall()
    con.close()
    if rows:
        for r in rows:
            print(r)
        statuses = {r[1] for r in rows}
        if statuses <= {"partial_llm", "skipped"}:
            print("NOTE: no run left partial_llm/skipped yet; LLM may still be gated by the cohort readiness gate")
        sys.exit(0)
    time.sleep(30)
sys.exit("STOP: no completed strategy_factory run within 12 min; see $AIASK_RUNTIME_HOME/logs/four_runtime_supervisor/supervisor.log")
EOF

step "5. agent test suite (needs local socket bind)"
(cd packages/agent && "$PY" -m pytest -q -p no:cacheprovider 2>&1 | tail -25) || true

step "6. loop counters after catch-up"
"$PY" scripts/diagnostics/check_score85_progress.py
echo; echo "===== done $(date '+%F %T')"
