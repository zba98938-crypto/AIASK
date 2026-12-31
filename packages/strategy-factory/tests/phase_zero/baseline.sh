#!/bin/bash
# Run from repository root with a previously bootstrapped validation interpreter.
set -euo pipefail
workspace="$PWD"
d=packages/strategy-factory/tests/phase_zero
export AIASK_PROJECT_ROOT="$PWD" AIASK_FACTORY_PYTHON="$PWD/.aiask-local/envs/validation/bin/python"
. scripts/project_runtime.sh
unset PYTHONPATH
export TZ=UTC
py="$AIASK_FACTORY_PYTHON"
base=$(git rev-parse '6351b7c^{commit}')
umask 077
out="$PWD/artifacts/four-factory/P0/runs/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$out"
echo "$out"
if [ -n "${P0_ROSTER:-}" ]; then "$py" -B "$d/roster.py" "$P0_ROSTER" "$out/roster.csv"; fi
tmp=$(mktemp -d "$TMPDIR/p0.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home"
mkdir -p "$HOME" "$tmp/src"
git archive "$base" | tar -xf - -C "$tmp/src"
date -u > "$out/start.txt"
echo "$base" > "$out/commit.txt"
run(){
    name="$1"; shift
    rc=0
    "$@" > "$out/$name.log" 2>&1 || rc=$?
    { printf '%s\t%s\t%s\t' "$name" "$rc" "$PWD"; printf '"%s" ' "$@"; echo; } >> "$out/commands.txt"
    tail -2 "$out/$name.log"
    return "$rc"
}
"$py" -B "$d/registry.py" > "$out/selected.txt"
probes(){
 local rc=0
 run "$1" "$py" -B -m pytest -p no:cacheprovider -v --tb=short --junitxml="$out/$1.xml" "$d/probes.py" || rc=$?
 if [ "$rc" -gt 1 ]; then exit "$rc"; fi
}
run quality-default env -u AKSHARE_QUALITY_PROFILE "$py" -B "$d/research.py"
run quality-lite env AKSHARE_QUALITY_PROFILE=lite "$py" -B "$d/research.py"
run quality-active "$py" -B "$d/research.py"
run deps "$py" -B scripts/dependencies/profiles.py check --installed
run check make check PY="$py"
run freeze "$py" -B -m pip freeze
run pip "$py" -B -m pip check
(
 cd "$tmp/src"
 export AIASK_PROJECT_ROOT="$PWD"
 export PYTHONPATH="$PWD:$PWD/packages/strategy-factory/src:$PWD/packages/aiask-quant-core/src:$PWD/packages/akshare-mcp/src"
 run imports "$py" -B -c 'import strategy_factory,akshare_mcp,aiask_quant_core,pathlib
for module in (strategy_factory,akshare_mcp,aiask_quant_core):
 print(module.__file__)
 assert pathlib.Path(module.__file__).resolve().is_relative_to(pathlib.Path.cwd())'
 for pkg in strategy-factory akshare-mcp aiask-quant-core; do
    run "base-$pkg" "$py" -B -m pytest -p no:cacheprovider --collect-only -q "packages/$pkg/tests"
 done
 run base-tests "$py" -B -m pytest -p no:cacheprovider -q -rs packages/strategy-factory/tests/test_{factory_run_contract,candidate_identity_evidence,oos_freeze,oos_maturity,cycle_status_resolution,factory_control_ledger,tradeability_gate}.py packages/aiask-quant-core/tests/test_strategy_lifecycle_ledger_evidence.py
 mkdir -p "$d"
 cp "$workspace/$d/"{__init__,fixtures,probes}.py "$d/"
 probes base-probes
)
for pkg in strategy-factory akshare-mcp aiask-quant-core; do
 run "$pkg" "$py" -B -m pytest -p no:cacheprovider --collect-only -q "packages/$pkg/tests"
done
run offline "$py" -B -m pytest -p no:cacheprovider -v "$d"
run protection "$py" -B -m pytest -p no:cacheprovider -v -rs --junitxml="$out/protection.xml" $(cat "$out/selected.txt")
probes current-probes
date -u > "$out/end.txt"
"$py" -B "$d/signoff.py" "$out"
