"""The old and current diagnostic commands must never create or modify a DB."""
from __future__ import annotations

from contextlib import closing
import importlib.util
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
DIAGNOSTICS = ROOT / "scripts" / "diagnostics"


def _load_module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_install_diagnostic_tracks_selected_stores_without_creating_them(tmp_path, monkeypatch):
    script = _load_module(ROOT / "scripts/diagnostics/check_local_install.py")
    monkeypatch.setenv("AIASK_RUNTIME_HOME", str(tmp_path))
    for name in ("AIASK_SQLITE_PATH", "AKSHARE_MCP_SQLITE_PATH", "STRATEGY_FACTORY_TASK_BOARD_PATH"):
        monkeypatch.delenv(name, raising=False)
    board = tmp_path / "data/db/strategy_factory_task_board.sqlite3"
    assert any(state == "missing" and str(board) in detail for _, state, detail in script.check_databases())
    assert not board.exists()
    for target in (board, tmp_path / "board #20%.db"):
        target.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(target)) as conn:
            conn.execute("CREATE TABLE factory_tasks(id INTEGER)")
        source = "AIASK_RUNTIME_HOME"
        if target != board:
            source = "STRATEGY_FACTORY_TASK_BOARD_PATH"
            monkeypatch.setenv(source, str(target))
        rows = script.check_databases()
        assert any(state == "ok" and str(target) in detail and source in detail for _, state, detail in rows)
    assert not (tmp_path / "data/db/akshare_mcp.sqlite3").exists()


def test_read_only_connection_refuses_writes_and_closes_on_error(tmp_path, monkeypatch):
    readonly = _load_module(DIAGNOSTICS / "_readonly.py")
    path = tmp_path / ("空 白?#.sqlite" if os.name != "nt" else "空 白#.sqlite")
    monkeypatch.setenv("AIASK_SQLITE_PATH", str(path))
    with pytest.raises(sqlite3.OperationalError, match="unable to open"):
        with readonly.open_readonly():
            pytest.fail("the database should not have been created")
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE sentinel (value INTEGER)")
    before = path.read_bytes()
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        with readonly.open_readonly() as db:
            assert db.execute("PRAGMA query_only").fetchone() == (1,)
            db.execute("PRAGMA query_only = OFF")
            db.execute("INSERT INTO sentinel VALUES (1)")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        db.execute("SELECT 1")
    assert path.read_bytes() == before


@pytest.mark.parametrize("explicit_path", [False, True])
@pytest.mark.parametrize("command", ["monitor_position_aging", "monitor_signal_alignment"])
def test_diagnostic_commands_run_from_another_directory(tmp_path, explicit_path, command):
    path = tmp_path / ("行情 #?.sqlite3" if os.name != "nt" else "行情 #.sqlite3")
    env = {**os.environ, "AIASK_SQLITE_PATH": str(path)}
    env.pop("PYTHONPATH", None)
    script = ROOT / "scripts/monitoring" / f"{command}.py"

    def run(*args):
        return subprocess.run(
            [sys.executable, "-B", str(script), *args], cwd=tmp_path, env=env,
            capture_output=True, text=True, timeout=20,
        )

    missing = run()
    assert missing.returncode != 0
    assert "unable to open" in missing.stderr
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE strategies(id TEXT PRIMARY KEY, name TEXT, status TEXT, strategy_type TEXT);
            CREATE TABLE strategy_trade_positions(
                position_id TEXT, strategy_id TEXT, code TEXT, remaining_shares INTEGER,
                opened_at TEXT, status TEXT
            );
            CREATE TABLE strategy_signals(strategy_id TEXT, signal INTEGER, signal_date TEXT);
            INSERT INTO strategies VALUES ('a','Strategy A','active','alpha'),('b','Strategy B','active','beta');
            INSERT INTO strategy_trade_positions VALUES
                ('1','a','000001',10,date('now','-40 days'),'open'),
                ('2','a','000002',20,date('now','-3 days'),'open'),
                ('3','b','000003',10,NULL,'open');
            INSERT INTO strategy_signals VALUES ('a',-1,date('now','-2 days'));
        """)
    before = path.read_bytes()
    if explicit_path:
        env["AIASK_SQLITE_PATH"] = str(tmp_path / "unused.sqlite3")
    result = run(str(path)) if explicit_path else run()
    env["AIASK_SQLITE_PATH"] = str(path)
    assert result.returncode == 0, result.stderr
    assert path.read_bytes() == before
    if command == "monitor_position_aging":
        assert "Total open positions: 3" in result.stdout
        assert "Strategy A" in result.stdout and "Unknown" in result.stdout
    else:
        assert "Strategies with open positions: 2" in result.stdout
        assert "1 with exit ( 50.0%)" in result.stdout
        assert "Never" in result.stdout

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM strategy_trade_positions")
    empty = run()
    assert empty.returncode == 0, empty.stderr
    if command == "monitor_signal_alignment":
        assert "no_open_positions" in empty.stdout
        assert "100.0%" not in empty.stdout


def test_entrypoint_inventory_blocks_resurrection_and_missing_modules(tmp_path):
    check = _load_module(ROOT / "scripts/diagnostics/check_script_inventory.py").check_migration
    table = tmp_path / "docs/ops/entrypoint-migration.md"
    table.parent.mkdir(parents=True)
    table.write_text("| `old.py` | `-m example.cli` |", encoding="utf-8")
    assert len(check(tmp_path)) == 1
    target = tmp_path / "packages/example/src/example/cli.py"
    target.parent.mkdir(parents=True)
    target.touch()
    assert check(tmp_path) == []
    (tmp_path / "old.py").touch()
    assert len(check(tmp_path)) == 1


def test_launchd_render_is_explicit_and_does_not_install(tmp_path):
    directory = ROOT / "deploy" / "launchd"
    module = _load_module(directory / "render.py")
    output = tmp_path / "review & only"
    runtime = tmp_path / "runtime & logs"
    files = module.render(ROOT, Path(sys.executable), runtime, output)
    assert len(files) == 2 and not runtime.exists()
    for path in files:
        assert path.parent == output and path.suffix == ".plist"
        config = plistlib.loads(path.read_bytes())
        assert config["EnvironmentVariables"]["AIASK_RUNTIME_HOME"] == str(runtime)
        assert config["ProgramArguments"][0] == sys.executable
        args = config["ProgramArguments"]
        if path.name == "com.aiask.factories.plist":
            assert args[2:4] == ["-m", "strategy_factory.cli.supervisor"]
            sources = config["EnvironmentVariables"]["PYTHONPATH"].split(os.pathsep)
            assert str(ROOT / "packages/strategy-factory/src") in sources
            assert all(Path(p).resolve().is_relative_to(ROOT) for p in sources)
        else:
            assert Path(args[2]).is_file()
        assert Path(config["StandardErrorPath"]).is_relative_to(runtime)
        assert config["WorkingDirectory"] == str(ROOT)
        assert not config["RunAtLoad"]
    with pytest.raises(FileExistsError):
        module.render(ROOT, Path(sys.executable), runtime, output)


@pytest.mark.parametrize("reader", ["aiask_readiness", "_shadow_common", "_shadow_snapshots",
                                    "check_paper_evidence_independence", "check_paper_fill_integrity"])
def test_readers_do_not_open_a_shortened_filename(tmp_path, monkeypatch, reader):
    """A literal # in a filename cannot strip the suffix or the read-only flag."""
    scripts = ROOT / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    monkeypatch.syspath_prepend(str(scripts / "ops"))
    db = tmp_path / ("市场#100%20?.sqlite3" if os.name != "nt" else "市场#100%20.sqlite3")
    with closing(sqlite3.connect(db)) as con:
        con.executescript("""
            CREATE TABLE kline_1d(code TEXT);
            CREATE TABLE stocks(stock_code TEXT);
            INSERT INTO stocks VALUES ('600009');
            CREATE TABLE factor_values(code TEXT);
            CREATE TABLE paper_trades(stock_code TEXT, trade_time TEXT, trade_type TEXT, price REAL, account_id TEXT);
            CREATE TABLE paper_positions(stock_code TEXT, updated_at TEXT, cost_price REAL, account_id TEXT, quantity INTEGER);
            INSERT INTO paper_positions VALUES ('600009','2026-10-09',2.0,'demo',1);
        """)
    before = db.read_bytes()
    if reader == "aiask_readiness":
        module = _load_module(DIAGNOSTICS / f"{reader}.py")
        assert module._sqlite_business_probe(db)["table_rows"]["stocks"] == 1
    elif reader == "_shadow_common":
        from _shadow_common import check_shadow_schema

        assert "stocks" in check_shadow_schema(db)["tables"]
    elif reader == "_shadow_snapshots":
        from _shadow_snapshots import collect_local_snapshot

        assert collect_local_snapshot(db)["status"] == "degraded"
    elif reader == "check_paper_evidence_independence":
        module = _load_module(DIAGNOSTICS / f"{reader}.py")
        assert module.diagnose(db)["position_code_counts"] == {"600009": 1}
    else:
        module = _load_module(DIAGNOSTICS / f"{reader}.py")
        # This fixture deliberately lacks the complete paper order schema.
        with pytest.raises(sqlite3.OperationalError, match="paper_orders"):
            module.audit(db)
    assert list(tmp_path.iterdir()) == [db]
    assert db.read_bytes() == before
