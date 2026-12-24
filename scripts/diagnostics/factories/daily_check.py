#!/usr/bin/env python3
"""Daily strategy metrics. Signal dates only have calendar-day resolution."""

from datetime import datetime

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import high_skill_by_lane, show_lanes


def main():
    print(f"策略工厂每日快速检查 - {datetime.now():%Y-%m-%d %H:%M:%S}")
    with open_readonly() as db:
        show_lanes(db)
        print("[高 Skill 策略，五日前向样本 ≥ 3，命中率 ≥ 55%]")
        distribution = high_skill_by_lane(db)
        for lane, count in distribution.items():
            print(f"  {lane}: {count}")
        print(f"  总计: {sum(distribution.values())}")
        new_strategies = db.execute(
            "SELECT COUNT(*) FROM strategies WHERE datetime(created_at) >= datetime('now','-1 day')"
        ).fetchone()[0]
        signals = db.execute(
            "SELECT COUNT(*) FROM strategy_signals WHERE date(signal_date) = date('now','localtime')"
        ).fetchone()[0]
        print(f"最近 24 小时新增策略: {new_strategies}")
        print(f"今天的信号: {signals}")
        if not distribution:
            print("当前样本中无命中率达到 55% 的策略，需结合样本量和门禁记录核对。")


if __name__ == "__main__":
    main()
