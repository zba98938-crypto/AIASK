#!/usr/bin/env python3
"""
实时监控手动 run_once 执行
"""

import time
from datetime import datetime

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _integration_paths import runtime_path
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import lane_counts


def check_formal():
    with open_readonly() as db:
        return lane_counts(db).get("formal_incubation", 0)


def main():
    print("=" * 80)
    print(f"监控手动 run_once - {datetime.now().strftime('%H:%M:%S')}")
    print("=" * 80)

    initial_formal = check_formal()
    print(f"\n[启动] formal_incubation: {initial_formal}")
    print("\n等待 Phase 执行...")
    print("(每 10 秒检查一次，按 Ctrl+C 停止)\n")

    check_count = 0
    while True:
        time.sleep(10)
        check_count += 1

        current_formal = check_formal()
        now = datetime.now().strftime("%H:%M:%S")

        if current_formal != initial_formal:
            print(f"\n{now} [!] formal_incubation 变化: {initial_formal} -> {current_formal}")
            print("=" * 80)
            print("提交通道数量已变化，请核对具体策略的审计记录。")
            print("=" * 80)
            break
        else:
            print(f"{now} [{check_count}] formal: {current_formal} (等待中...)")

        if check_count >= 60:  # 10 分钟后停止
            print(f"\n{now} [超时] 10 分钟后仍无变化")
            print("建议检查日志:")
            print(runtime_path("logs", "incubation_manual_run_*.log"))
            break


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n监控已停止")
