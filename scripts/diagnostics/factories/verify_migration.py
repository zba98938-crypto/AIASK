#!/usr/bin/env python3
"""Describe old and current lane records without modifying the physical schema."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import high_skill_by_lane, show_lanes, strategy_rows


def main():
    with open_readonly() as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(strategies)")}
        if "incubating" in columns:
            print("旧版 incubating 列分布")
            for value, count in db.execute("SELECT incubating, COUNT(*) FROM strategies GROUP BY incubating"):
                print(f"  {value or '(NULL)'}: {count}")
        else:
            print("当前结构从 params.submission_lane 读取通道，无需添加旧版 incubating 列。")
        show_lanes(db)
        high = high_skill_by_lane(db).get("observe_incubation", 0)
        print(f"observe_incubation 中的高 skill 策略数: {high}")
        print("策略状态与提交通道对照")
        for status, lane, count in db.execute(f"""
            SELECT status, recorded_lane, COUNT(*) FROM ({strategy_rows(db)})
            GROUP BY status, recorded_lane ORDER BY status, COUNT(*) DESC
        """):
            print(f"  {status} → {lane}: {count}")


if __name__ == "__main__":
    main()
