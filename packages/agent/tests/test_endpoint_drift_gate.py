"""P1-1 gate: endpoint drift must stay fully explained by the allowlist.

The source of truth is the CURRENT HTTP surface, not a committed snapshot:
the gate loads a temporary route inventory (exported from the
live FastAPI app via ``scripts/code_graph/export_live_routes.py``) and
fails when a live application path lacks a valid allowlist reason, or when
a static ``/v1/desktop/*`` path has lost its covering catch-all route.
Comparing two static committed files against each other made the gate
inert; ``--live-routes`` makes it a real drift gate.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CHECKER = REPO_ROOT / "scripts" / "code_graph" / "check_endpoint_drift.py"
EXPORTER = REPO_ROOT / "scripts" / "code_graph" / "export_live_routes.py"
ALLOWLIST = REPO_ROOT / "reports" / "code-graph" / "endpoint-allowlist.json"
LIVE_ROUTES = REPO_ROOT / "reports" / "code-graph" / "live-routes.json"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_endpoint_drift", CHECKER)
    assert spec and spec.loader, "could not load endpoint drift checker"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _export_live_routes(destination: Path) -> None:
    """Always measure this revision; never overwrite the committed snapshot."""
    subprocess.run(
        [sys.executable, str(EXPORTER), "--out", str(destination)],
        check=True, capture_output=True, text=True, timeout=120,
    )
    assert destination.is_file(), "current application did not export routes"


@pytest.mark.skipif(not CHECKER.exists(), reason="drift checker missing")
def test_endpoint_drift_is_fully_explained(tmp_path) -> None:
    checker = _load_checker()
    live_routes = tmp_path / "current-routes.json"
    _export_live_routes(live_routes)
    def methods(path):
        return sorted((r["method"], r["path"]) for r in json.loads(path.read_bytes())["application_routes"])

    assert methods(live_routes) == methods(LIVE_ROUTES)
    rc = checker.main([
        "--live-routes", str(live_routes),
        "--allowlist", str(ALLOWLIST),
    ])
    assert rc == 0, "live endpoint drift gate failed; run check_endpoint_drift.py --live-routes for details"


@pytest.mark.skipif(not ALLOWLIST.exists(), reason="allowlist missing")
def test_allowlist_reasons_are_valid() -> None:
    checker = _load_checker()
    allow = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
    for path, reason in allow.get("server_only", {}).items():
        assert reason in checker.VALID_SERVER_REASONS, f"bad reason {reason!r} for {path}"
    for path, reason in allow.get("desktop_only", {}).items():
        assert reason in checker.VALID_DESKTOP_REASONS, f"bad reason {reason!r} for {path}"


def test_stale_route_fails_without_explicit_warning_flag(tmp_path):
    checker = _load_checker()
    live = tmp_path / "live.json"
    live.write_text('{"application_routes": []}')
    allowed = tmp_path / "allowed.json"
    allowed.write_text('{"server_only": {"/v1/removed": "server_capability"}}')
    args = ["--live-routes", str(live), "--allowlist", str(allowed)]
    assert checker.main(args) == 1
    assert checker.main([*args, "--warn-stale"]) == 0
