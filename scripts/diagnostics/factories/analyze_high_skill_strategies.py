#!/usr/bin/env python3
"""Inspect the 20 highest five-day positive-return rates and counts by status."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import SKILL_QUERY


def main():
    source = f"""
        SELECT s.id, s.name, s.status, s.created_at, skill.signal_count, skill.hit_rate,
               skill.avg_return, skill.first_signal, skill.last_signal
        FROM strategies s JOIN ({SKILL_QUERY}) skill ON s.id = skill.strategy_id
        WHERE skill.hit_rate >= 0.55
    """
    with open_readonly() as db:
        rows = db.execute(source + " ORDER BY hit_rate DESC, signal_count DESC, s.id LIMIT 20").fetchall()
        print(f"高 Skill 策略详细分析（前 20 个，本次展示 {len(rows)} 个）")
        for i, (sid, name, status, created, signals, rate, avg, first, last) in enumerate(rows, 1):
            print(f"{i}. 策略 ID: {sid}")
            print(f"   名称: {name or '(无名称)'} 状态: {status} 创建时间: {created}")
            print(f"   信号数: {signals} 命中率: {rate:.1%} 平均收益: {avg:.2%}")
            print(f"   信号时间: {first} ~ {last}")
        print("高 Skill 策略的状态分布")
        for status, count in db.execute(
            f"SELECT status, COUNT(*) FROM ({source}) GROUP BY status ORDER BY COUNT(*) DESC"
        ):
            print(f"  {status}: {count}")


if __name__ == "__main__":
    main()
