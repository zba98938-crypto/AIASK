#!/usr/bin/env python3
"""Report recorded lanes and measured forward returns without inferring admission."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import SKILL_QUERY, show_lanes


def main():
    with open_readonly() as db:
        show_lanes(db)
        total, observed, strategies = db.execute("""
            SELECT COUNT(*), COUNT(f.actual_return), COUNT(DISTINCT sig.strategy_id)
            FROM signal_forward_returns f LEFT JOIN strategy_signals sig
              ON sig.id = f.signal_id AND f.actual_return IS NOT NULL
        """).fetchone()
        print(f"signal_forward_returns 记录数: {total} 已有收益: {observed}")
        print(f"有前向收益的策略数: {strategies}")
        rows = db.execute(f"""
            SELECT s.id, m.signal_count, m.hit_rate, m.avg_return
            FROM strategies s JOIN ({SKILL_QUERY}) m ON m.strategy_id=s.id
            ORDER BY m.hit_rate DESC, s.id
        """)
        high = medium = low = 0
        print("五日前向命中率最高的策略（至少 3 个样本，命中率 ≥ 55%，最多 5 个）")
        for sid, count, rate, avg in rows:
            if rate >= 0.55:
                high += 1
                if high <= 5:
                    print(f"  {sid} 样本={count} 命中率={rate:.2%} 平均收益={avg:.2%}")
            elif rate >= 0.50:
                medium += 1
            else:
                low += 1
        print(f"≥3样本的策略: {high + medium + low}")
        print(f"  hit_rate ≥0.55: {high}")
        print(f"  0.50 ≤ hit_rate <0.55: {medium}")
        print(f"  hit_rate <0.50: {low}")
        print("准入原因请核对对应的质量报告和门禁决策。")


if __name__ == "__main__":
    main()
