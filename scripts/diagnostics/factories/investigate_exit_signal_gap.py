#!/usr/bin/env python3
"""对照当前信号跟踪范围，汇总历史卖出信号、订单和仍有持仓的样例。"""

import asyncio

if __package__:
    from .check_execution_universe_consistency import open_snapshot, tracking_snapshot
else:
    from check_execution_universe_consistency import open_snapshot, tracking_snapshot


def investigate_exit_signal_gap(conn, tracked):
    # 1. 统计 exit signal
    cursor = conn.execute(
        """
        SELECT COUNT(*)
        FROM strategy_signals
        WHERE signal = -1
        """
    )
    exit_signal_count = cursor.fetchone()[0]
    print(f"\n[1] Exit Signal 数量: {exit_signal_count}")

    # Count strategies once and avoid multiplying signals by orders. A NULL
    # strategy_id on an unrelated sell must not invalidate the comparison.
    rows = conn.execute(
        """
        WITH exits AS (
            SELECT strategy_id, COUNT(*) AS signals
            FROM strategy_signals WHERE signal = -1
            GROUP BY strategy_id
        )
        SELECT e.strategy_id, s.status, e.signals,
               EXISTS (SELECT 1 FROM paper_orders po WHERE po.strategy_id = e.strategy_id
                         AND po.direction IN ('sell', 'exit', 'short')) AS has_order
        FROM exits e LEFT JOIN strategies s ON s.id = e.strategy_id
        ORDER BY e.signals DESC, e.strategy_id
        """
    ).fetchall()
    gaps = [row for row in rows if not row["has_order"]]
    print(f"[2] 有 exit signal 但无 exit order 的策略: {len(gaps)}")
    print("\n[3] 示例策略（有 exit signal 但无 exit order）")
    examples = gaps[:5]
    for row in examples:
        print(f"  - {row['strategy_id']}: status={row['status']}, exit_signals={row['signals']}")

    # 4. 检查这些策略是否有 open position
    strategies_with_open = 0
    if examples:
        strategy_ids = [row["strategy_id"] for row in examples]
        placeholders = ",".join("?" * len(strategy_ids))

        cursor = conn.execute(
            f"""
            SELECT
                strategy_id,
                COUNT(*) as position_count,
                SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END) as open_count
            FROM strategy_trade_positions
            WHERE strategy_id IN ({placeholders})
            GROUP BY strategy_id
            """,
            strategy_ids,
        )

        print("\n[4] 这些策略的持仓情况:")
        position_map = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
        for sid in strategy_ids:
            if sid in position_map:
                total, open_count = position_map[sid]
                print(f"  - {sid[:8]}...: {open_count}/{total} open positions")
                if open_count > 0:
                    strategies_with_open += 1
            else:
                print(f"  - {sid[:8]}...: 无持仓")

        print(f"\n  有 open position 的策略: {strategies_with_open}/{len(strategy_ids)}")

    ids = set(tracked)
    with_exit = ids.intersection(row["strategy_id"] for row in rows)
    outside = {row["strategy_id"] for row in gaps} - ids
    print(f"[5] 信号跟踪范围 {len(ids)} 个策略，其中有历史卖出信号 {len(with_exit)} 个。")
    print(f"[6] 无卖单的策略中，未进入信号跟踪范围 {len(outside)} 个。")
    print("本次按策略汇总历史记录。个别信号需另核对证券、日期、账户和订单状态。")


async def main():
    async with open_snapshot() as db:
        tracked, _, _ = await tracking_snapshot(db)
        investigate_exit_signal_gap(db.connection, tracked)


if __name__ == "__main__":
    asyncio.run(main())
