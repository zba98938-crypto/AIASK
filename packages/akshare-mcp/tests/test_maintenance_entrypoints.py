"""Exercise maintenance commands with a private checkout-local runtime, never the operator's DB."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def command(tmp_path):
    runtime = tmp_path / "runtime"
    db = runtime / "data/db/market.sqlite3"
    board = runtime / "data/db/board.sqlite3"
    db.parent.mkdir(parents=True)
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(str(p) for p in sorted(ROOT.glob("packages/*/src"))),
        "AIASK_PROJECT_ROOT": str(ROOT),
        "AIASK_RUNTIME_HOME": str(runtime),
        "AIASK_SQLITE_PATH": str(db),
        "AKSHARE_MCP_SQLITE_PATH": str(db),
        "STRATEGY_FACTORY_TASK_BOARD_PATH": str(board),
        "AIASK_LOAD_PROJECT_ENV": "0",
        "AIASK_AGENT_LOAD_PROJECT_ENV": "0",
        "STRATEGY_FACTORY_OBSERVE_D_GRADE_ENABLED": "1",
        "INCUBATION_FACTORY_PAPER_INTAKE_ENABLED": "1",
        "BROKER_ALLOW_WRITE": "0",
        "LIVE_TRADING_ENABLED": "0",
    }

    def invoke(script, *args, success=True, **overrides):
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts" / script), *args],
            env={**env, **overrides}, cwd=tmp_path, timeout=70,
            text=True, capture_output=True, stdin=subprocess.DEVNULL,
        )
        assert (result.returncode == 0) == success, (result.stdout, result.stderr)
        return result.stdout

    return db, board, invoke


def test_init_creates_the_factory_schema_and_a_usable_board_twice(command):
    db, board, invoke = command
    for _ in range(2):
        invoke("db_init.py")
        assert board.is_file() and db.is_file()
        with closing(sqlite3.connect(board.as_uri() + "?mode=ro", uri=True)) as con:
            assert con.execute("SELECT count(*) FROM factory_tasks").fetchone() == (0,)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            assert con.execute("SELECT count(*) FROM strategy_task_runs").fetchone() == (0,)
            assert con.execute("SELECT count(*) FROM strategies").fetchone() == (0,)


def test_stale_report_is_read_only_and_apply_is_scoped(command):
    db, _, invoke = command
    invoke("db_init.py")
    with closing(sqlite3.connect(db)) as con, con:
        con.executemany(
            "INSERT INTO strategy_task_runs(task_name,status,started_at) VALUES (?, 'running', '2001-01-01')",
            [("mine",), ("other",)],
        )
    before = db.read_bytes()
    report = invoke("reclaim_stale_task_runs.py", "--task-name", "mine")
    assert "mine" in report and "other" not in report
    assert db.read_bytes() == before
    assert "reclaimed: 1" in invoke("reclaim_stale_task_runs.py", "--apply", "--task-name", "mine")
    assert "reclaimed: 0" in invoke("reclaim_stale_task_runs.py", "--apply", "--task-name", "mine")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        assert dict(con.execute("SELECT task_name,status FROM strategy_task_runs")) == {
            "mine": "timed_out", "other": "running",
        }


@pytest.mark.parametrize("script", [
    "reclaim_stale_task_runs.py",
    "factories/check_evidence_chain_completeness.py",
    "factories/check_execution_universe_consistency.py",
    "factories/check_lifecycle_ledger_consistency.py",
    "factories/check_quality_session_lifecycle_integration.py",
    "factories/investigate_exit_signal_gap.py",
])
def test_reports_cannot_initialize_a_missing_market_database(command, script):
    db, board, invoke = command
    invoke(script, success=False)
    assert not db.exists() and not board.exists()


@pytest.mark.parametrize(("script", "args"), [
    ("factories/check_p1_integration.py", ()),
    ("factories/check_p2_contract_unification.py", ()),
    ("ops/run_dev_v1_ops.py", ("verify",)),
])
def test_offline_integration_checks_use_live_contracts_without_writing_a_db(command, script, args):
    db, board, invoke = command
    output = invoke(script, *args)
    assert "PASS" in output and "FAIL" not in output
    assert not db.exists() and not board.exists()


def test_calendar_window_excludes_future_bars_and_can_read_reserved_characters(command):
    db, board, invoke = command
    db = db.with_name("行情 #1?.db" if os.name != "nt" else "行情 #1.db")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("CREATE TABLE kline_1d(time TEXT, code TEXT)")
        con.execute("CREATE TABLE margin_market_flow(trade_date TEXT)")
        con.execute("INSERT INTO kline_1d VALUES ('2026-10-08 15:00:00', '000001'), ('2026-10-10','000001')")
        con.execute("INSERT INTO margin_market_flow VALUES ('2026-10-10')")
    before = db.read_bytes()
    text = invoke(
        "check_trading_calendar_agreement.py", "--from", "2026-10-08", "--to", "2026-10-08", "--json",
        AIASK_SQLITE_PATH=str(db), AKSHARE_MCP_SQLITE_PATH=str(db),
    )
    report = json.loads(text)
    assert report["attested_trading_days"] == 1 and report["agree"] is True
    assert report["from_exchange"] == 0
    assert db.read_bytes() == before and not board.exists()
    assert list(db.parent.iterdir()) == [db]


@pytest.mark.parametrize(("script", "args"), [
    ("backfill_hitrate_stuck_outcomes.py", ("--dry-run",)),
    ("factories/repair_incubation_warmup_pool.py", ()),
])
def test_previews_do_not_bootstrap_a_missing_market_database(command, script, args):
    db, board, invoke = command
    invoke(script, *args, success=False)
    assert not db.exists() and not board.exists()


def test_read_only_reports_on_a_populated_factory_schema(command):
    db, _, invoke = command
    invoke("db_init.py")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO strategies(id, name, strategy_type, status) VALUES ('mock', 'Demo', 'momentum', 'incubating')")
        con.execute("INSERT INTO strategy_incubation_accounts(strategy_id, account_id) VALUES ('mock', 'paper-demo')")
        con.execute("INSERT INTO strategy_signals(strategy_id, signal_date, code, signal) "
                    "VALUES ('mock', '2026-10-08', '000001', -1)")
    before = db.read_bytes()
    for script in (
        "check_lifecycle_ledger_consistency", "check_quality_session_lifecycle_integration",
        "check_execution_universe_consistency", "investigate_exit_signal_gap",
    ):
        text = invoke(f"factories/{script}.py")
        assert "Traceback" not in text and "查询策略 mock 失败" not in text
        if script == "check_lifecycle_ledger_consistency":
            assert "signal_to_order_blocked" in text and "所有查询结果一致" in text
        assert db.read_bytes() == before
    # A signal without orders or provenance must be reported, not accepted.
    output = invoke("factories/check_evidence_chain_completeness.py", success=False)
    assert "signal" in output and "order" in output
    assert db.read_bytes() == before
    data = json.loads(invoke("backfill_hitrate_stuck_outcomes.py", "--dry-run"))
    assert data["dry_run"] is True
    assert db.read_bytes() == before


def test_scope_report_shows_actual_disagreement_without_modifying_the_store(command):
    db, _, invoke = command
    invoke("db_init.py")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO strategies(id,name,strategy_type,status) VALUES ('not-bound','Demo','momentum','incubating')")
        con.execute("INSERT INTO strategy_signals(strategy_id,signal_date,code,signal) "
                    "VALUES ('not-bound','2026-10-08','000001',-1)")
        # An unrelated order with NULL strategy_id must not hide this strategy.
        con.execute("INSERT INTO paper_orders(account_id,code,direction,shares) VALUES ('other','000002','sell',100)")
    before = db.read_bytes()
    scope = invoke("factories/check_execution_universe_consistency.py", success=False)
    assert "仅孵化与观察" in scope and "not-bound" in scope
    report = invoke("factories/investigate_exit_signal_gap.py")
    assert "有 exit signal 但无 exit order 的策略: 1" in report
    assert "未进入信号跟踪范围 1" in report
    assert db.read_bytes() == before


def test_previews_do_not_write_even_when_historical_schema_needs_migrations(command):
    db, _, invoke = command
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE legacy(payload TEXT)")
    before = db.read_bytes()
    invoke("backfill_hitrate_stuck_outcomes.py", "--dry-run", success=False)
    assert db.read_bytes() == before
    assert list(db.parent.iterdir()) == [db]


def test_calendar_empty_weekend_does_not_claim_agreement(command):
    db, _, invoke = command
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE kline_1d(time TEXT, code TEXT)")
        con.execute("CREATE TABLE margin_market_flow(trade_date TEXT)")
    result = json.loads(invoke("check_trading_calendar_agreement.py", "--from", "2026-10-10",
                               "--to", "2026-10-11", "--json"))
    assert result["agree"] is False and result["reason"] == "no_market_evidence"
