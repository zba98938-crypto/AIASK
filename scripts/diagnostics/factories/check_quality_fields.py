#!/usr/bin/env python3
"""Inspect gate fields for a bounded sample of observe candidates."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import object_fields, strategy_rows


def main():
    with open_readonly() as conn:
        print("=" * 80)
        print("Quality Gate Field Analysis")
        print("=" * 80)

        # 检查 strategies 表有哪些质量门槛相关列
        cursor = conn.execute("PRAGMA table_info(strategies)")
        columns = [row[1] for row in cursor]

        quality_columns = [
            col for col in columns if "gate" in col.lower() or "hard" in col.lower() or "ready" in col.lower()
        ]
        print("\nQuality gate related columns:")
        for col in quality_columns:
            print(f"  - {col}")

        # 检查 observe_incubation 策略的 params 中的关键字段
        cursor = conn.execute(f"""
            SELECT id, valid_params
            FROM ({strategy_rows(conn)})
            WHERE recorded_lane = 'observe_incubation'
            LIMIT 3
        """)

        print("\nSample strategies (first 3):")
        print("-" * 80)

        for row in cursor:
            sid = row[0]
            params = object_fields(row[1])

            print(f"\nStrategy: {str(sid)[:40]}...")

            # 检查关键字段
            key_fields = [
                "compiled_dsl",
                "evidence_chain",
                "prediction_contract",
                "trade_prediction_contract",
                "confidence_contract",
                "hard_gate_passed",
                "compile_stable_ready",
                "execution_hard_gate_passed",
                "formal_readiness_blockers",
            ]

            for field in key_fields:
                value = params.get(field)
                if value is None:
                    print(f"  {field}: (missing)")
                elif isinstance(value, (dict, list)):
                    print(f"  {field}: {type(value).__name__} with {len(value)} items")
                else:
                    print(f"  {field}: {value}")

        print("\n" + "=" * 80)


if __name__ == "__main__":
    main()
