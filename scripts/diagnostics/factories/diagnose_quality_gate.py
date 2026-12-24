"""Report evidence and contract coverage independently of gate decisions."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import object_fields, percentage, show_contract_coverage


def main():
    with open_readonly() as db:
        # The original table stored metadata in payload. Later versions added
        # dedicated columns. Keep measured zeroes and validate JSON before use.
        cols = {row[1] for row in db.execute("PRAGMA table_info(strategy_signal_evidence)")}
        fields = ("source_type", "proxy_only", "raw_confidence", "calibrated_confidence", "build_mode")
        projections = []
        for key in fields:
            value = f"CASE WHEN json_valid(payload) THEN json_extract(payload, '$.{key}') END"
            if key in cols:
                value = f"COALESCE({key}, {value})"
            projections.append(f"{value} AS {key}")
        source = f"SELECT signal_id, strategy_id, payload, {', '.join(projections)} FROM strategy_signal_evidence"
        print("[1] Evidence proxy_only 分布")
        for proxy, mode, count in db.execute(f"""
            SELECT proxy_only, build_mode, COUNT(*) FROM ({source}) GROUP BY 1, 2 ORDER BY COUNT(*) DESC
        """):
            print(f"  proxy_only={proxy}, build_mode={mode}: {count:,}")
        print("[2] observe 策略的语义契约字段覆盖率")
        show_contract_coverage(db)
        print("[3] 已关联证据的 observe 策略")
        show_contract_coverage(db, with_evidence=True)
        print("[4] Evidence 置信度字段覆盖率")
        total, raw, calibrated = db.execute(f"""
            SELECT COUNT(*), COUNT(raw_confidence), COUNT(calibrated_confidence) FROM ({source})
        """).fetchone()
        print(f"  总 evidence: {total:,}")
        print(f"  raw_confidence: {raw:,} ({percentage(raw, total)})")
        print(f"  calibrated_confidence: {calibrated:,} ({percentage(calibrated, total)})")
        sample = db.execute(f"SELECT * FROM ({source}) ORDER BY signal_id LIMIT 1").fetchone()
        if sample:
            signal, strategy, payload, *values = sample
            print(f"[5] signal_id: {signal} strategy_id: {strategy}")
            for key, value in zip(fields, values, strict=True):
                print(f"  {key}: {value}")
            data = object_fields(payload)
            for key in ("semantic_contract_status", "semantic_contract_missing_fields"):
                print(f"  {key}: {data.get(key)}")


if __name__ == "__main__":
    main()
