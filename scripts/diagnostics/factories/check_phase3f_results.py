#!/usr/bin/env python3
"""Count observed execution audit results, retaining legacy snapshot support."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly


def main():
    with open_readonly() as db:
        current = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_execution_audit_snapshots'"
        ).fetchone()
        if current:
            source = """
                SELECT strategy_id, execution_hard_gate_passed AS passed,
                       verdict_status AS verdict, verdict_reasons AS reasons
                FROM strategy_execution_audit_snapshots WHERE submission_lane='observe_incubation'
            """
        else:
            source = """
                SELECT strategy_id, hard_gate_passed AS passed, execution_audit_gate_status AS verdict,
                       execution_audit_gate_blockers AS reasons
                FROM execution_audit_snapshot WHERE incubating='observe_incubation'
            """
        total, passed, failed = db.execute(f"""
            SELECT COUNT(*), COUNT(*) FILTER (WHERE passed=1), COUNT(*) FILTER (WHERE passed=0)
            FROM ({source})
        """).fetchone()
        print("Phase 3f Quality Gate Results (observe_incubation)")
        print(f"  Total: {total}")
        print(f"  hard_gate_passed=1: {passed}")
        print(f"  hard_gate_passed=0: {failed}")
        print(f"  unknown: {total - passed - failed}")
        print("Gate Status Distribution:")
        for verdict, count in db.execute(
            f"SELECT verdict, COUNT(*) FROM ({source}) GROUP BY verdict ORDER BY COUNT(*) DESC"
        ):
            print(f"  {verdict or '(null)'}: {count}")
        print("Sample strategies (first 5):")
        for sid, value, verdict, reasons in db.execute(f"SELECT * FROM ({source}) ORDER BY strategy_id LIMIT 5"):
            print(f"  {sid} hard_gate_passed: {value} gate_status: {verdict} blockers: {reasons}")


if __name__ == "__main__":
    main()
