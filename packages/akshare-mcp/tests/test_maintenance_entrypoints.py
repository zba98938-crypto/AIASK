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


def test_adapter_probe_registers_factory_tables_and_removes_scratch_db(command):
    db, board, invoke = command
    report = invoke("testing/scenarios/probe_real_adapter_init.py", PYTHONPATH="")
    assert "PASS: all 5 event-driven tables" in report
    assert not db.exists() and not board.exists()
    assert not list(db.parents[2].rglob("probe.sqlite3*"))


def test_init_creates_the_factory_schema_and_a_usable_board_twice(command):
    db, board, invoke = command
    ledgers = []
    for _ in range(2):
        invoke("ops/maintenance/db_init.py")
        assert board.is_file() and db.is_file()
        with closing(sqlite3.connect(board.as_uri() + "?mode=ro", uri=True)) as con:
            assert con.execute("SELECT count(*) FROM factory_tasks").fetchone() == (0,)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            assert con.execute("SELECT count(*) FROM strategy_task_runs").fetchone() == (0,)
            assert con.execute("SELECT count(*) FROM strategies").fetchone() == (0,)
            market = con.execute("SELECT * FROM market_schema_migrations ORDER BY rowid").fetchall()
            assert "strategy_signals_action_metadata_backfill_v1" in dict(market)
            versions = con.execute("SELECT * FROM mcp_schema_migrations ORDER BY id").fetchall()
            assert [row[2][:3] for row in versions if row[1] == "app_core"] == [
                "001", "002", "003", "004", "005",
            ]
            ledgers.append((versions, market, con.execute("PRAGMA schema_version").fetchone()))
    assert ledgers[0] == ledgers[1]


def test_legacy_migration_only_changes_schema_on_successful_execution(command):
    db, _, invoke = command
    script = "ops/factories/migrate_schema_status_to_incubating.py"
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript("""
            CREATE TABLE strategies(id TEXT PRIMARY KEY, status TEXT);
            INSERT INTO strategies VALUES ('a', 'submitted'), ('b', 'listed');
            CREATE TRIGGER fail_update BEFORE UPDATE ON strategies
            WHEN OLD.id = 'a' BEGIN SELECT RAISE(ABORT, 'fixture'); END;
        """)
    before = db.read_bytes()
    invoke(script)
    invoke(script, "--dry-run")
    assert db.read_bytes() == before and not (db.parent / "backups").exists()
    invoke(script, "--execute", "--no-backup", success=False)
    with closing(sqlite3.connect(db)) as con, con:
        assert con.execute("SELECT * FROM strategies ORDER BY id").fetchall() == [("a", "submitted"), ("b", "listed")]
        con.execute("DROP TRIGGER fail_update")
    invoke(script, "--execute")
    invoke(script, "--execute", "--no-backup")
    with closing(sqlite3.connect(db)) as con:
        assert dict(con.execute("SELECT id, incubating FROM strategies")) == {
            "a": "observe_incubation", "b": "production",
        }
    backup, = (db.parent / "backups").glob("*.sqlite3")
    with closing(sqlite3.connect(backup)) as con:
        assert con.execute("SELECT * FROM strategies ORDER BY id").fetchall() == [("a", "submitted"), ("b", "listed")]


def test_stale_report_is_read_only_and_apply_is_scoped(command):
    db, _, invoke = command
    invoke("ops/maintenance/db_init.py")
    with closing(sqlite3.connect(db)) as con, con:
        con.executemany(
            "INSERT INTO strategy_task_runs(task_name,status,started_at) VALUES (?, 'running', '2001-01-01')",
            [("mine",), ("other",)],
        )
    before = db.read_bytes()
    report = invoke("ops/maintenance/reclaim_stale_task_runs.py", "--task-name", "mine")
    assert "mine" in report and "other" not in report
    assert db.read_bytes() == before
    assert "reclaimed: 1" in invoke("ops/maintenance/reclaim_stale_task_runs.py", "--apply", "--task-name", "mine")
    assert "reclaimed: 0" in invoke("ops/maintenance/reclaim_stale_task_runs.py", "--apply", "--task-name", "mine")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        assert dict(con.execute("SELECT task_name,status FROM strategy_task_runs")) == {
            "mine": "timed_out", "other": "running",
        }


@pytest.mark.parametrize("script", [
    "ops/maintenance/reclaim_stale_task_runs.py",
    "diagnostics/factories/check_evidence_chain_completeness.py",
    "diagnostics/factories/check_execution_universe_consistency.py",
    "diagnostics/factories/check_lifecycle_ledger_consistency.py",
    "diagnostics/factories/check_quality_session_lifecycle_integration.py",
    "diagnostics/factories/investigate_exit_signal_gap.py",
])
def test_reports_cannot_initialize_a_missing_market_database(command, script):
    db, board, invoke = command
    invoke(script, success=False)
    assert not db.exists() and not board.exists()


@pytest.mark.parametrize(("script", "args"), [
    ("testing/scenarios/check_p1_integration.py", ()),
    ("testing/scenarios/check_p2_contract_unification.py", ()),
    ("ops/run_dev_v1_ops.py", ("verify",)),
    ("legacy/dev_v1_ops/verify/_e2e_p0_p1_force.py", ()),
    ("legacy/dev_v1_ops/verify/_e2e_v5_pr1.py", ()),
    ("legacy/dev_v1_ops/verify/_verify_v5_pr1_isolated.py", ()),
])
def test_offline_integration_checks_use_live_contracts_without_writing_a_db(command, script, args):
    db, board, invoke = command
    output = invoke(script, *args)
    assert "PASS" in output and "FAIL" not in output
    if "p0_p1" in script or "run_dev_v1_ops" in script:
        assert "OFF + 有方法" in output
    if "v5_pr1" in script:
        assert "multiple_testing_mode" in output and "multiple_testing_inject_status" in output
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
        "diagnostics/check_trading_calendar_agreement.py", "--from", "2026-10-08", "--to", "2026-10-08", "--json",
        AIASK_SQLITE_PATH=str(db), AKSHARE_MCP_SQLITE_PATH=str(db),
    )
    report = json.loads(text)
    assert report["attested_trading_days"] == 1 and report["agree"] is True
    assert report["from_exchange"] == 0
    assert db.read_bytes() == before and not board.exists()
    assert list(db.parent.iterdir()) == [db]


@pytest.mark.parametrize(("script", "args"), [
    ("data/backfill/backfill_hitrate_stuck_outcomes.py", ("--dry-run",)),
    ("ops/factories/repair_incubation_warmup_pool.py", ()),
])
def test_previews_do_not_bootstrap_a_missing_market_database(command, script, args):
    db, board, invoke = command
    invoke(script, *args, success=False)
    assert not db.exists() and not board.exists()


def test_read_only_reports_on_a_populated_factory_schema(command):
    db, _, invoke = command
    invoke("ops/maintenance/db_init.py")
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
        text = invoke(f"diagnostics/factories/{script}.py")
        assert "Traceback" not in text and "查询策略 mock 失败" not in text
        if script == "check_lifecycle_ledger_consistency":
            assert "signal_to_order_blocked" in text and "所有查询结果一致" in text
        assert db.read_bytes() == before
    # A signal without orders or provenance must be reported, not accepted.
    output = invoke("diagnostics/factories/check_evidence_chain_completeness.py", success=False)
    assert "signal" in output and "order" in output
    assert db.read_bytes() == before
    data = json.loads(invoke("data/backfill/backfill_hitrate_stuck_outcomes.py", "--dry-run"))
    assert data["dry_run"] is True
    assert db.read_bytes() == before


def test_scope_report_shows_actual_disagreement_without_modifying_the_store(command):
    db, _, invoke = command
    invoke("ops/maintenance/db_init.py")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO strategies(id,name,strategy_type,status) VALUES ('not-bound','Demo','momentum','incubating')")
        con.execute("INSERT INTO strategy_signals(strategy_id,signal_date,code,signal) "
                    "VALUES ('not-bound','2026-10-08','000001',-1)")
        # An unrelated order with NULL strategy_id must not hide this strategy.
        con.execute("INSERT INTO paper_orders(account_id,code,direction,shares) VALUES ('other','000002','sell',100)")
    before = db.read_bytes()
    scope = invoke("diagnostics/factories/check_execution_universe_consistency.py", success=False)
    assert "仅孵化与观察" in scope and "not-bound" in scope
    report = invoke("diagnostics/factories/investigate_exit_signal_gap.py")
    assert "有 exit signal 但无 exit order 的策略: 1" in report
    assert "未进入信号跟踪范围 1" in report
    assert db.read_bytes() == before


def test_previews_do_not_write_even_when_historical_schema_needs_migrations(command):
    db, _, invoke = command
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE legacy(payload TEXT)")
    before = db.read_bytes()
    invoke("data/backfill/backfill_hitrate_stuck_outcomes.py", "--dry-run", success=False)
    assert db.read_bytes() == before
    assert list(db.parent.iterdir()) == [db]


def test_calendar_empty_weekend_does_not_claim_agreement(command):
    db, _, invoke = command
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE kline_1d(time TEXT, code TEXT)")
        con.execute("CREATE TABLE margin_market_flow(trade_date TEXT)")
    result = json.loads(invoke("diagnostics/check_trading_calendar_agreement.py", "--from", "2026-10-10",
                               "--to", "2026-10-11", "--json"))
    assert result["agree"] is False and result["reason"] == "no_market_evidence"


def test_paper_reports_use_the_actual_schema_and_literal_filename(command):
    db, _, invoke = command
    selected = db.with_name("验证#?%20.db" if os.name != "nt" else "验证#%20.db")
    invoke("ops/maintenance/db_init.py", AIASK_SQLITE_PATH=str(selected), AKSHARE_MCP_SQLITE_PATH=str(selected))
    # Keep the WAL writer open. A read-only query must see committed frames,
    # including the new position which is not yet in the main database.
    with closing(sqlite3.connect(selected)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute("""INSERT INTO paper_accounts(id, name, initial_capital, current_capital, total_value)
                        VALUES ('paper-001', 'demo', 10000, 10000, 10000)""")
        conn.execute("""INSERT INTO paper_positions(account_id,stock_code,stock_name,quantity,cost_price)
                        VALUES ('paper-001','600009','Demo',100,3.1)""")
        conn.commit()
        wal = selected.with_name(selected.name + "-wal")
        assert wal.stat().st_size > 0
        frames = wal.read_bytes()
        files = set(selected.parent.iterdir())
        before = selected.read_bytes()
        report = json.loads(invoke("diagnostics/check_paper_fill_integrity.py", "--db", str(selected), "--json"))
        assert report["positions"]["open_count"] == 1 and report["fill_count"] == 0
        counts = json.loads(invoke("diagnostics/check_paper_evidence_independence.py", "--db", str(selected)))
        assert counts["position_code_counts"] == {"600009": 1}
        assert selected.read_bytes() == before
        assert not db.exists() and set(selected.parent.iterdir()) == files
        assert wal.read_bytes() == frames


def test_financial_comparison_samples_the_requested_year(tmp_path, monkeypatch, capsys):
    import runpy

    script = ROOT / "scripts" / "data/probes/check_financials_agreement.py"
    db = tmp_path / ("财务#?%20.db" if os.name != "nt" else "财务#%20.db")
    monkeypatch.setenv("AIASK_SQLITE_PATH", str(db))
    monkeypatch.setattr(sys, "path", list(sys.path))
    main = runpy.run_path(str(script))["main"]
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("CREATE TABLE financials(stock_code TEXT,report_date TEXT,eps REAL)")
        con.execute("INSERT INTO financials VALUES ('600009','2024-12-31',1),('600001','2025-12-31',2)")
    before = db.read_bytes()
    calls = []

    def fake_remote(code, year):
        calls.append((code, year))
        return {"2024-12-31": {"eps": 1}}

    monkeypatch.setitem(main.__globals__, "fetch_financial_indicators", fake_remote)
    monkeypatch.setitem(main.__globals__, "INDICATOR_MAP", {"eps": ("eps", "EPS")})
    capsys.readouterr()
    assert main(["--sample", "10", "--year", "2024", "--json"]) == 0
    assert calls == [("600009", 2024)]
    assert json.loads(capsys.readouterr().out)["stats"]["eps"]["rate"] == 1
    assert db.read_bytes() == before and list(tmp_path.iterdir()) == [db]


def test_incubation_verification_is_a_single_dry_run_with_project_report(command, tmp_path):
    db, board, invoke = command
    standalone = "strategy_factory.runtime.standalone_providers:configure_standalone_runtime_services"
    out = invoke("testing/run_factory_verification.py",
                 AIASK_STRATEGY_FACTORY_RUNTIME_CONFIGURATOR=standalone)
    path = tmp_path / "runtime/reports/testing/factory_run_result.json"
    assert path.is_file() and str(path) in out
    result = json.loads(path.read_text())
    assert result["status"] == "completed" and result["dry_run"] is True
    assert result["strategies_verified"] == 0 and not result.get("phase_failures")
    assert not (tmp_path / "factory_run_result.json").exists()
    assert not board.exists()
    assert not db.exists()


def test_market_bar_comparison_uses_the_configured_literal_db_and_closes_on_error(tmp_path, monkeypatch):
    import runpy

    db = tmp_path / "行情 #100%20.db"
    monkeypatch.setenv("AIASK_SQLITE_PATH", str(db))
    monkeypatch.setattr(sys, "path", list(sys.path))
    run = runpy.run_path(str(ROOT / "scripts/data/probes/check_kline_history_agreement.py"))["run"]
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("CREATE TABLE kline_1d(code TEXT, time TEXT, close REAL, volume REAL)")
        con.execute("INSERT INTO kline_1d VALUES ('600009','2024-01-03',1.0,100)")
    before = db.read_bytes()
    monkeypatch.setitem(run.__globals__, "_bars", lambda *_: [("2024-01-03", 1, 100)])
    monkeypatch.setitem(run.__globals__, "PAUSE_SECONDS", 0)
    assert run(5, 3)["totals"]["compared"] == 1
    opened = []

    def fail(db, *_):
        opened.append(db)
        raise RuntimeError("invalid sample")

    monkeypatch.setitem(run.__globals__, "_sample_codes", fail)
    with pytest.raises(RuntimeError, match="invalid sample"):
        run(5, 3)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].execute("SELECT 1")
    assert db.read_bytes() == before and list(tmp_path.iterdir()) == [db]


# Every direct query entry in the operational inventory. monitor_manual_run
# starts polling only after its first successful query.
STATUS_QUERIES = [
    "diagnostics/check_contract_fields.py", "diagnostics/check_evidence.py", "diagnostics/quick_check.py", "diagnostics/verify_contracts.py",
    "diagnostics/factories/analyze_high_skill_strategies.py", "diagnostics/factories/check_formal_count.py",
    "diagnostics/factories/check_four_factories_readiness.py", "diagnostics/factories/check_phase3f_results.py",
    "diagnostics/factories/check_quality_fields.py", "diagnostics/factories/daily_check.py",
    "diagnostics/factories/dashboard_full_monitor.py", "diagnostics/factories/diagnose_formal_simple.py",
    "diagnostics/factories/diagnose_paper_orders.py", "diagnostics/factories/diagnose_quality_gate.py",
    "diagnostics/factories/diagnose_signal_evidence.py", "diagnostics/factories/diagnose_submitted_queue.py",
    "diagnostics/factories/verify_migration.py", "legacy/dev_v1_ops/query/_check_v5_pr1_in_db.py",
    "legacy/dev_v1_ops/query/_query_incubation_status.py", "legacy/dev_v1_ops/query/_query_p0_baseline.py",
]


@pytest.mark.parametrize("script", [*STATUS_QUERIES, "monitoring/monitor_manual_run.py"])
def test_inventory_readers_do_not_create_missing_files(command, script):
    db, board, invoke = command
    invoke(script, success=False)
    assert not list(db.parent.iterdir()) and not board.exists()


def test_inventory_queries_on_the_current_schema(command):
    db, board, invoke = command
    invoke("ops/maintenance/db_init.py")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("PRAGMA journal_mode = DELETE")
    before = db.read_bytes(), board.read_bytes()
    errors = []
    for script in STATUS_QUERIES:
        try:
            invoke(script)
        except AssertionError as exc:
            errors.append((script, str(exc)[-550:]))
    assert (db.read_bytes(), board.read_bytes()) == before
    assert not errors, "\n".join(f"{name} {error}" for name, error in errors)


@pytest.fixture
def strategy_snapshot(command):
    db, _, invoke = command
    invoke("ops/maintenance/db_init.py")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("PRAGMA journal_mode = DELETE")
        con.executemany(
            "INSERT INTO strategies(id,name,strategy_type,status,params) VALUES (?, 'test', 'test', ?, ?)",
            [
                ("trade-only", "submitted", '{"submission_lane":"observe_incubation","compiled_dsl":{}}'),
                ("signal-only", "incubating", '{"submission_lane":"observe_incubation"}'),
                ("formal", "incubating", '{"submission_lane":"formal_incubation"}'),
                ("forecast", "incubating", '{"incubation_budget_track":"formal_incubation"}'),
                ("bad", "submitted", "{broken"), ("null", None, "null"),
            ],
        )
        con.execute("INSERT INTO strategy_incubation_accounts(strategy_id,account_id,stage) VALUES ('bad','a','candidate')")
        con.execute("""INSERT INTO paper_trades(id,account_id,stock_code,stock_name,trade_type,price,quantity,amount,
                    trade_time,strategy_id) VALUES ('t','a','600001','test','buy',1,1,1,'2024-01-01','trade-only')""")
        con.execute("""INSERT INTO paper_orders(account_id,code,direction,shares,strategy_id,signal_id)
                    VALUES ('a','600001','buy',1,'trade-only','sig'), ('b','600002','buy',1,NULL,NULL)""")
        con.executemany("INSERT INTO strategy_signals(id,strategy_id,signal_date,code,signal) VALUES (?, 'signal-only', ?, '600001', 1)",
                        [(i, f"2024-01-0{i}") for i in range(1, 5)])
        con.executemany("INSERT INTO signal_forward_returns(signal_id,forward_days,actual_return) VALUES (?,5,?)",
                        [(1, 0.1), (2, 0.1), (3, 0.0), (4, None)])
        con.execute("""INSERT INTO strategy_signal_evidence(id,signal_id,strategy_id,evidence_id,raw_confidence,payload)
                    VALUES ('e1','1','signal-only','1',0,'{bad'), ('e2','2',NULL,'2',NULL,'null')""")
        con.executemany("""INSERT INTO strategy_execution_audit_snapshots(strategy_id,snapshot_id,submission_lane,
                    execution_hard_gate_passed,verdict_status) VALUES (?,?,'observe_incubation',?,?)""",
                        [("trade-only", "t", 0, "blocked"), ("signal-only", "s", None, "missing")])
    return db, invoke


def test_inventory_separates_submission_lane_from_budget_and_account_stage(strategy_snapshot):
    db, invoke = strategy_snapshot
    out = invoke("diagnostics/factories/check_formal_count.py")
    assert "formal_incubation: 1" in out and "observe_incubation: 2" in out
    assert "unknown: 3" in out and "转正成功" not in out
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("ALTER TABLE strategies ADD COLUMN incubating TEXT")
        con.execute("UPDATE strategies SET incubating='formal_incubation' WHERE id IN ('trade-only','null')")
    legacy = invoke("diagnostics/factories/check_formal_count.py")
    assert "formal_incubation: 2" in legacy and "observe_incubation: 2" in legacy


def test_inventory_differentiates_missing_returns_and_true_zero(strategy_snapshot):
    _, invoke = strategy_snapshot
    out = invoke("diagnostics/factories/analyze_high_skill_strategies.py")
    assert "signal-only" in out and "66.7%" in out and "信号数: 3" in out
    assert "样本=3" in invoke("diagnostics/factories/diagnose_formal_simple.py")
    assert "可转 formal" not in invoke("diagnostics/factories/dashboard_full_monitor.py")


def test_inventory_matches_trade_and_signal_sets_and_nullable_links(strategy_snapshot):
    _, invoke = strategy_snapshot
    out = invoke("diagnostics/factories/diagnose_signal_evidence.py")
    assert "Signal Evidence Gap: 1" in out and "trade-only" in out
    orders = invoke("diagnostics/factories/diagnose_paper_orders.py")
    assert "600001" in orders and "600002" in orders and "1 个策略" in orders
    assert "Unique signal_ids: 2" in invoke("diagnostics/check_evidence.py")


def test_inventory_gate_reads_recorded_verdict_and_handles_malformed_payloads(strategy_snapshot):
    _, invoke = strategy_snapshot
    gate = invoke("diagnostics/factories/check_phase3f_results.py")
    assert "hard_gate_passed=0: 1" in gate and "hard_gate_passed=1: 0" in gate
    assert "unknown: 1" in gate and "blocked" in gate
    quality = invoke("diagnostics/factories/diagnose_quality_gate.py")
    assert "raw_confidence: 1 (50.0%)" in quality
    assert "compiled_dsl: 1 (50.0%)" in invoke("diagnostics/verify_contracts.py")
    assert "无法通过 hard_gate" not in invoke("diagnostics/verify_contracts.py")
    fields = invoke("diagnostics/factories/check_quality_fields.py")
    assert "trade-only" in fields and "signal-only" in fields and "Strategy: formal" not in fields


def test_inventory_preflight_checks_selected_runtime_and_reports_only_static_readiness(command, tmp_path):
    _, _, invoke = command
    invoke("ops/maintenance/db_init.py")
    logs = tmp_path / "runtime/logs/strategy_factory_quality_sessions/strategy_factory_quality_fixture"
    logs.mkdir(parents=True)
    (logs / "session.lock.json").write_text("{}")
    out = invoke("diagnostics/factories/check_four_factories_readiness.py")
    assert logs.name in out and "没有信号数据" in out and "可以启动四工厂" not in out
    assert "失败:" not in invoke("legacy/dev_v1_ops/query/_query_incubation_status.py")
    assert "总览" in invoke("ops/run_dev_v1_ops.py", "status", STRATEGY_LLM_MAX_CONCURRENCY="unknown")


def test_v2_market_diagnostic_refuses_to_create_missing_database(tmp_path, monkeypatch):
    import runpy

    monkeypatch.setattr(sys, "path", list(sys.path))
    market = tmp_path / "market #1?.sqlite3"
    monkeypatch.setenv("AIASK_SQLITE_PATH", str(market))
    check = runpy.run_path(str(ROOT / "packages/akshare-mcp/_verify_v2_fixes.py"))["verify_fix4_db_cleanup"]
    with pytest.raises(sqlite3.OperationalError):
        check()
    assert not market.exists()
    with closing(sqlite3.connect(market)) as db, db:
        db.execute("CREATE TABLE kline_1d(code,close)")
    assert check() is False
    with closing(sqlite3.connect(market)) as db, db:
        db.execute("INSERT INTO kline_1d VALUES ('sh000001',3200)")
    assert check() is True


def test_inventory_old_snapshot_layout_and_unlinked_orders(command):
    db, _, invoke = command
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript("""
            CREATE TABLE strategies(id, status, incubating);
            INSERT INTO strategies VALUES ('legacy','submitted','observe_incubation');
            CREATE TABLE paper_orders(id INTEGER PRIMARY KEY, strategy_id, stock_code, direction, status);
            INSERT INTO paper_orders VALUES (1,'legacy','600001','buy','pending');
            CREATE TABLE execution_audit_snapshot(strategy_id, incubating, hard_gate_passed,
              execution_audit_gate_status, execution_audit_gate_blockers);
            INSERT INTO execution_audit_snapshot VALUES ('legacy','observe_incubation',1,'passed','[]');
        """)
    before = db.read_bytes()
    assert "observe_incubation: 1" in invoke("diagnostics/quick_check.py")
    assert "hard_gate_passed=1: 1" in invoke("diagnostics/factories/check_phase3f_results.py")
    assert "关联覆盖率未知" in invoke("diagnostics/factories/diagnose_paper_orders.py")
    assert db.read_bytes() == before
