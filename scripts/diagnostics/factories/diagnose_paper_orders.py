#!/usr/bin/env python3
"""Check order links and candidate coverage, without assuming every order has a strategy."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import percentage, strategy_rows


def main():
    with open_readonly() as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(paper_orders)")}
        if not columns:
            print("paper_orders 表不存在")
            return
        total = db.execute("SELECT COUNT(*) FROM paper_orders").fetchone()[0]
        print(f"[总记录数] {total:,}")
        if not {"strategy_id", "signal_id"}.issubset(columns):
            print("缺少 strategy_id 或 signal_id 列，关联覆盖率未知")
            return
        linked, strategies = db.execute("""
            SELECT COUNT(*), COUNT(DISTINCT strategy_id) FROM paper_orders WHERE trim(signal_id) <> ''
        """).fetchone()
        print(f"[有 signal_id] {linked:,} ({percentage(linked, total)})")
        print(f"[有 signal_id 的策略数] {strategies:,}")
        code = "code" if "code" in columns else "stock_code"
        for row in db.execute(
            f"SELECT id, strategy_id, signal_id, {code}, direction, status FROM paper_orders ORDER BY id LIMIT 3"
        ):
            print("  " + " | ".join(str(value) if value is not None else "(NULL)" for value in row))
        candidates = db.execute(f"""
            SELECT COUNT(DISTINCT po.strategy_id) FROM paper_orders po
            JOIN ({strategy_rows(db)}) s ON s.id = po.strategy_id
            WHERE trim(po.signal_id) <> '' AND s.recorded_lane = 'observe_incubation'
        """).fetchone()[0]
        print(f"observe + 有 signal_id 的 orders: {candidates:,} 个策略")


if __name__ == "__main__":
    main()
