"""Sample contract fields and the structure of one observe candidate."""

from collections import Counter

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diagnostics._readonly import open_readonly
from diagnostics._strategy_snapshot import CONTRACTS, object_fields, percentage, strategy_rows


def main():
    with open_readonly() as db:
        counts = Counter()
        total = 0
        for (raw,) in db.execute("SELECT params FROM strategies ORDER BY id LIMIT 100"):
            total += 1
            params = object_fields(raw)
            counts.update(key for key in CONTRACTS if params.get(key) is not None)
        print(f"Checked first {total} strategies:")
        for key in CONTRACTS:
            print(f"  {key}: {counts[key]}/{total} ({percentage(counts[key], total)})")
        sample = db.execute(f"""
            SELECT valid_params FROM ({strategy_rows(db)})
            WHERE recorded_lane = 'observe_incubation' ORDER BY id LIMIT 1
        """).fetchone()
        if sample:
            params = object_fields(sample[0])
            print(f"Sample params has {len(params)} top-level keys")
            lineage = params.get("candidate_lineage_contract")
            if isinstance(lineage, dict):
                print(f"  candidate_lineage_contract keys: {list(lineage)[:10]}")


if __name__ == "__main__":
    main()
