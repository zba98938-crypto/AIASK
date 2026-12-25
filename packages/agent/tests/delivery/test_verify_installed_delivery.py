"""Exercise the installed acceptance probe without touching an installed prefix."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from aiask_quant_core.testing import checkout_root

SCRIPT = checkout_root(__file__) / "scripts/testing/verify_installed_delivery.py"


@pytest.fixture
def probe():
    spec = importlib.util.spec_from_file_location("delivery_acceptance", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_staging_ignores_source_tree_and_inherited_provider_env(probe, tmp_path, monkeypatch):
    polluted = ("OPENAI_API_KEY", "QMT_PATH", "PYTHONPATH", "AIASK_PROJECT_ROOT", "AKSHARE_MCP_ENV")
    for key in polluted:
        monkeypatch.setenv(key, "must-not-leak")
    env = probe.environment(tmp_path, Path(sys.executable))
    assert not set(polluted) & env.keys()
    for key in ("AIASK_RUNTIME_HOME", "AIASK_AGENT_HOME", "AIASK_SQLITE_PATH", "TMPDIR", "HOME",
                "MPLCONFIGDIR", "XDG_CACHE_HOME", "NUMBA_CACHE_DIR"):
        assert Path(env[key]).resolve().is_relative_to(tmp_path.resolve())
    assert env["AKSHARE_MCP_STARTUP_PROFILE"] == "tool-only"
    assert env["MCP_TRANSPORT"] == "stdio"
    assert env["AIASK_LOAD_PROJECT_ENV"] == env["AIASK_AGENT_LOAD_PROJECT_ENV"] == "0"
    assert env["DATA_SYNC_SCHEDULER_ENABLED"] == env["STARTUP_VALIDATION_ENABLED"] == "0"
    assert env["LIVE_TRADING_ENABLED"] == env["BROKER_ALLOW_WRITE"] == "0"


def test_resource_integrity_rejects_missing_or_changed_skills(probe, tmp_path):
    bundle = tmp_path / "bundle"
    path = bundle / "demo/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("initial")
    manifest = {"demo/SKILL.md": hashlib.sha256(path.read_bytes()).hexdigest()}
    (bundle / "manifest.sha256.json").write_text(json.dumps(manifest))
    assert probe.verify_bundle(bundle) == {"demo"}
    path.write_text("modified")
    with pytest.raises(ValueError, match="manifest"):
        probe.verify_bundle(bundle)
    path.unlink()
    with pytest.raises(ValueError, match="manifest"):
        probe.verify_bundle(bundle)


def test_result_channel_rejects_silent_failures_and_wrong_factory(probe):
    message = {"factory": "factor_mining", "contract_version": "aiask.factory_result.v1",
               "result": {"success": False, "error": "not available"}}
    with pytest.raises(ValueError, match="factor_mining"):
        probe.runner_summary("factor_mining", message)
    with pytest.raises(ValueError, match="incubation"):
        probe.runner_summary("incubation", message)
    message["result"] = {"success": True, "admitted_count": 0, "raw_candidate_count": 0}
    assert probe.runner_summary("factor_mining", message)["success"] is True


SERVER = """
import json, sys
mode = sys.argv[1]
for line in sys.stdin:
    msg = json.loads(line)
    method = msg['method']
    if method == 'notifications/initialized':
        continue
    if method == 'initialize':
        result = {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}},
                  'serverInfo': {'name':'demo','version':'1.0'}}
    elif method == 'tools/list':
        cursor = msg.get('params', {}).get('cursor')
        result = {'tools':[{'name': 'second' if cursor else 'first', 'inputSchema':{'type':'object'}}]}
        if not cursor or mode == 'loop':
            result['nextCursor'] = 'page2'
    else:
        raise RuntimeError('unexpected request '+method)
    response = {'jsonrpc':'2.0', 'id':msg['id'], 'result':result}
    if mode == 'error':
        response.pop('result')
        response['error'] = {'code':-1,'message':'failed'}
    if mode == 'wrong':
        response['id'] = 999
    print(json.dumps(response), flush=True)
if mode == 'hang':
    import time
    time.sleep(30)
if mode == 'crash':
    sys.exit(8)
"""


def _stdio(probe, tmp_path, mode):
    command = [sys.executable, "-IB", "-c", SERVER, mode]
    env = probe.environment(tmp_path, Path(sys.executable))
    return asyncio.run(probe.run_process(command, tmp_path, env, 1 if mode == "hang" else 5, stdio=True))


def test_stdio_paginates_without_a_tool_call_then_closes(probe, tmp_path):
    result = _stdio(probe, tmp_path, "ok")
    assert result["server"] == "demo"
    assert result["tools"] == ["first", "second"]
    assert result["schemas"] == {"first": {"type": "object"}, "second": {"type": "object"}}


def test_tool_contract_compares_both_data_aliases_and_rejects_schema_drift(probe):
    schema = {"quote": {"type": "object", "additionalProperties": False}}
    contracts = {"akshare-mcp": schema}
    for name in ("akshare-mcp", "aiask-data-mcp"):
        probe.check_tool_contract(name, {"quote": dict(reversed(schema["quote"].items()))}, contracts)
        for observed in ({}, {**schema, "extra": {}}, {"quote": {"type": "object", "additionalProperties": 0}}):
            with pytest.raises(ValueError, match="tool contract drift"):
                probe.check_tool_contract(name, observed, contracts)


@pytest.mark.parametrize("mode", ["wrong", "error", "loop", "crash", "hang"])
def test_stdio_rejects_invalid_or_unclean_session(probe, tmp_path, mode):
    with pytest.raises((ValueError, TimeoutError, RuntimeError)):
        _stdio(probe, tmp_path, mode)


def test_guard_blocks_external_writes_and_network_in_a_separate_process(probe, tmp_path):
    folder = tmp_path / "staging"
    folder.mkdir()
    sample = tmp_path / "not-a-database"
    child = """
import runpy, socket, sqlite3, sys
from pathlib import Path
probe=runpy.run_path(sys.argv[1])
probe['guard_process'](Path.cwd())
target=Path(sys.argv[2])
for action in (lambda:target.write_text('wrong'),lambda:sqlite3.connect(target),
               lambda:socket.getaddrinfo('invalid.invalid',443)):
    try:
        action()
    except PermissionError:
        continue
    raise SystemExit('guard failed')
Path('ok').write_text('ok')
"""
    command = [sys.executable, "-IB", "-c", child, str(SCRIPT), str(sample)]
    asyncio.run(probe.run_process(command, folder, probe.environment(folder, Path(sys.executable)), 5))
    assert not sample.exists()
    assert (folder / "ok").read_text() == "ok"


def test_invalid_resource_reports_specific_file_and_other_resources(probe, tmp_path):
    (tmp_path / "ok.json").write_text('{"ready":true}')
    (tmp_path / "bad.json").write_text('{"incomplete":true')
    digests, errors = probe.resources_at(tmp_path, ["bad.json", "ok.json", "missing.json"])
    assert set(digests) == {"ok.json"}
    assert set(errors) == {"bad.json", "missing.json"}
    assert "JSONDecodeError" in errors["bad.json"]


@pytest.mark.parametrize(("factory", "result"), [
    ("strategy_factory", {"status": "success", "success": True, "data": {"run_id": "wrong-scheduler"}}),
    ("incubation", {"status": "failed"}),
    ("market_event_ingest", {"status": "completed", "events_fetched": 1}),
    ("factor_mining", {"status": "failed", "success": True, "admitted_count": 0, "raw_candidate_count": 0}),
])
def test_once_check_requires_the_expected_offline_result(probe, factory, result):
    with pytest.raises(ValueError, match=factory):
        probe.runner_summary(factory, {
            "contract_version": "aiask.factory_result.v1", "factory": factory, "result": result,
        })


def test_work_root_resolves_symlinks_inside_the_checkout(probe, tmp_path):
    project = tmp_path / "project"
    root = project / ".aiask-local/tmp"
    root.mkdir(parents=True)
    checkout = project / ".worktrees/branch"
    assert probe.valid_work_root(root, checkout)
    assert probe.valid_work_root(root, project)
    unrelated = tmp_path / "another-project/.aiask-local/tmp"
    unrelated.mkdir(parents=True)
    assert not probe.valid_work_root(unrelated, project)
    root.rmdir()
    root.symlink_to(unrelated, target_is_directory=True)
    assert not probe.valid_work_root(root, checkout)


def test_release_copy_checks_its_own_project_tmp_directory(probe, tmp_path):
    project = tmp_path / "repository"
    releases = project / ".aiask-local/releases"
    releases.mkdir(parents=True)
    expected = project / ".aiask-local/tmp"
    expected.mkdir()
    other = tmp_path / "sibling/.aiask-local/tmp"
    other.mkdir(parents=True)
    assert probe.valid_work_root(expected, releases)
    assert not probe.valid_work_root(other, releases)
    assert not probe.valid_work_root(expected, project / "releases")
    expected.rmdir()
    expected.symlink_to(other, target_is_directory=True)
    assert not probe.valid_work_root(expected, releases)
