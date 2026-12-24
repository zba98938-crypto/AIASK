#!/usr/bin/env python3
"""Compare submitted and incubating strategies using the same sample definition."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import SKILL_QUERY, percentage


def main():
    with open_readonly() as db:
        counts = {
            status: (total, high)
            for status, total, high in db.execute(f"""
            SELECT s.status, COUNT(*), COUNT(*) FILTER (WHERE skill.hit_rate >= 0.55)
            FROM strategies s LEFT JOIN ({SKILL_QUERY}) skill ON skill.strategy_id = s.id
            WHERE s.status IN ('submitted', 'incubating') GROUP BY s.status
        """)
        }
        for status in ("submitted", "incubating"):
            total, high = counts.get(status, (0, 0))
            print(f"总 {status} 策略: {total}")
            print(f"有高 skill 的 {status} 策略: {high}")
            print(f"占比: {percentage(high, total)}")
        print("最新的 5 个 submitted 策略:")
        for sid, created, size in db.execute("""
            SELECT id, created_at, LENGTH(CAST(params AS BLOB)) FROM strategies
            WHERE status = 'submitted' ORDER BY created_at DESC LIMIT 5
        """):
            print(f"  {sid} 创建:{created} params:{size}字节")


if __name__ == "__main__":
    main()
