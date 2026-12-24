#!/usr/bin/env python3
"""
策略工厂完整监控仪表板

监控候选质量、转正进度、关键指标
"""

import sys
from datetime import datetime, timedelta

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from _integration_paths import default_sqlite_path
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import SKILL_QUERY, show_lanes


def get_strategy_stats(conn):
    """策略状态统计"""
    cursor = conn.execute("""
        SELECT status, COUNT(*) as cnt
        FROM strategies
        GROUP BY status
        ORDER BY cnt DESC
    """)

    stats = {}
    total = 0
    for row in cursor:
        status, cnt = row
        stats[status] = cnt
        total += cnt

    return stats, total


def get_signal_stats(conn):
    """信号和前向收益统计"""
    # 总信号数
    cursor = conn.execute("SELECT COUNT(*) FROM strategy_signals")
    total_signals = cursor.fetchone()[0]

    # 有信号的策略数
    cursor = conn.execute("SELECT COUNT(DISTINCT strategy_id) FROM strategy_signals")
    strategies_with_signals = cursor.fetchone()[0]

    # 前向收益记录数
    cursor = conn.execute("SELECT COUNT(*) FROM signal_forward_returns")
    total_forward = cursor.fetchone()[0]

    # 有前向收益的策略数（通过 JOIN）
    cursor = conn.execute("""
        SELECT COUNT(DISTINCT sig.strategy_id)
        FROM strategy_signals sig
        JOIN signal_forward_returns sfr ON sig.id = sfr.signal_id
    """)
    strategies_with_forward = cursor.fetchone()[0]

    return {
        "total_signals": total_signals,
        "strategies_with_signals": strategies_with_signals,
        "total_forward": total_forward,
        "strategies_with_forward": strategies_with_forward,
    }


def get_skill_distribution(conn):
    """真实 skill 分布"""
    cursor = conn.execute(f"""
        SELECT s.id, m.signal_count, m.hit_rate, m.avg_return
        FROM strategies s JOIN ({SKILL_QUERY}) m ON m.strategy_id=s.id
        ORDER BY m.hit_rate DESC, s.id
    """)

    high_skill = []
    medium_skill = []
    low_skill = []

    for row in cursor:
        strategy_id, signal_count, hit_rate, avg_return = row
        if hit_rate >= 0.55:
            high_skill.append((strategy_id, signal_count, hit_rate, avg_return))
        elif hit_rate >= 0.50:
            medium_skill.append((strategy_id, signal_count, hit_rate, avg_return))
        else:
            low_skill.append((strategy_id, signal_count, hit_rate, avg_return))

    return {
        "high_skill": high_skill,
        "medium_skill": medium_skill,
        "low_skill": low_skill,
        "total_qualified": len(high_skill) + len(medium_skill) + len(low_skill),
    }


def get_paper_trading_stats(conn):
    """纸面交易统计"""
    # 账户数
    cursor = conn.execute("SELECT COUNT(*) FROM paper_accounts")
    total_accounts = cursor.fetchone()[0]

    # 订单数
    cursor = conn.execute("SELECT COUNT(*) FROM paper_orders")
    total_orders = cursor.fetchone()[0]

    # 成交数
    cursor = conn.execute("SELECT COUNT(*) FROM paper_trades")
    total_trades = cursor.fetchone()[0]

    # 持仓数
    cursor = conn.execute("SELECT COUNT(*) FROM paper_positions WHERE quantity > 0")
    open_positions = cursor.fetchone()[0]

    return {
        "total_accounts": total_accounts,
        "total_orders": total_orders,
        "total_trades": total_trades,
        "open_positions": open_positions,
    }


def get_recent_activity(conn, days=7):
    """最近活动统计"""
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

    # 最近新增策略
    cursor = conn.execute(
        """
        SELECT COUNT(*)
        FROM strategies
        WHERE created_at >= ?
    """,
        (cutoff,),
    )
    new_strategies = cursor.fetchone()[0]

    # 最近新增信号
    cursor = conn.execute(
        """
        SELECT COUNT(*)
        FROM strategy_signals
        WHERE signal_date >= ?
    """,
        (cutoff,),
    )
    new_signals = cursor.fetchone()[0]

    return {
        "days": days,
        "new_strategies": new_strategies,
        "new_signals": new_signals,
    }


def main():
    """主流程"""
    print("=" * 80)
    print("策略工厂监控仪表板")
    print("=" * 80)
    print(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    if not default_sqlite_path().exists():
        print(f"\n[ERROR] 数据库不存在: {default_sqlite_path()}")
        return 1

    with open_readonly() as conn:
        # 1. 策略状态
        print("\n[1] 策略状态分布")
        print("-" * 80)
        stats, total = get_strategy_stats(conn)

        print(f"  总策略数: {total}")
        print("\n  状态分布:")
        for status, cnt in sorted(stats.items(), key=lambda x: x[1], reverse=True):
            pct = cnt / total * 100 if total > 0 else 0
            print(f"    {str(status):20s}: {cnt:6d} ({pct:5.1f}%)")

        # 关键指标
        incubating = stats.get("incubating", 0)
        listed = stats.get("listed", 0)
        print("\n  关键指标:")
        print(f"    孵化中 (incubating): {incubating}")
        print(f"    已上线 (listed):     {listed}")

        # 2. 信号统计
        print("\n[2] 信号与前向收益")
        print("-" * 80)
        signal_stats = get_signal_stats(conn)

        print(f"  总信号数: {signal_stats['total_signals']}")
        print(f"  有信号的策略: {signal_stats['strategies_with_signals']}")
        print(f"  前向收益记录: {signal_stats['total_forward']}")
        print(f"  有前向证据的策略: {signal_stats['strategies_with_forward']}")

        # 3. Skill 分布
        print("\n[3] 历史命中率分布（5日前向，≥3样本）")
        print("-" * 80)
        skill = get_skill_distribution(conn)

        print(f"  有足够样本的策略数 (≥3样本): {skill['total_qualified']}")
        print(f"    高 skill (≥0.55):   {len(skill['high_skill'])}")
        print(f"    中 skill (0.50-0.55): {len(skill['medium_skill'])}")
        print(f"    低 skill (<0.50):    {len(skill['low_skill'])}")

        if skill["high_skill"]:
            print("\n  前 3 个高 skill 策略:")
            for i, (sid, cnt, hr, ar) in enumerate(skill["high_skill"][:3], 1):
                print(f"    {i}. {sid[:20]}... 样本={cnt} 命中率={hr:.1%} 收益={ar:.2%}")

        # 4. 纸面交易
        print("\n[4] 纸面交易统计")
        print("-" * 80)
        paper = get_paper_trading_stats(conn)

        print(f"  纸面账户: {paper['total_accounts']}")
        print(f"  纸面订单: {paper['total_orders']}")
        print(f"  纸面成交: {paper['total_trades']}")
        print(f"  当前持仓: {paper['open_positions']}")

        # 5. 最近活动
        print("\n[5] 最近 7 天活动")
        print("-" * 80)
        activity = get_recent_activity(conn, days=7)

        print(f"  新增策略: {activity['new_strategies']}")
        print(f"  新增信号: {activity['new_signals']}")

        print("[6] 通道记录与样本覆盖")
        show_lanes(conn)
        if not signal_stats["total_signals"]:
            print("暂无信号记录。")
        elif not skill["total_qualified"]:
            print("暂无足够的五日前向收益样本。")
        print("运行健康状态需另行核对工厂心跳、任务结果和数据时效。")
        return 0


if __name__ == "__main__":
    sys.exit(main())
