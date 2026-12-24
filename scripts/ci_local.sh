#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PY:-/opt/miniconda3/envs/aiask/bin/python}"

cd "$ROOT"
"$PY" -m compileall -q packages scripts tools
make test-root test PY="$PY"
