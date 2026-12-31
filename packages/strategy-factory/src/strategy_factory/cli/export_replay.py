"""Export one isolated replay from an offline copy without overwriting prior evidence."""

import argparse
import json
import os
from pathlib import Path
import sqlite3

from ..contracts.evidence import canonical, digest
from .compare_replay import (
    KINDS,
    _align_runs,
    _identifier,
    _index,
    _source,
    _unique,
    _validate_scope,
    candidate_index,
)


def export(plan, workload, side, version):
    if side not in ("old", "new"):
        raise ValueError("invalid_side")
    days, _, _ = _validate_scope(plan, workload)
    records = _source(plan, workload, side)
    table = {kind: _index(records[kind], days) for kind in KINDS}
    table["candidate_objects"] = candidate_index(records)
    if "run_pairs" in workload:
        _align_runs(workload["run_pairs"], side, records, table, days)
    ledger = {day: {kind: [] for kind in KINDS[1:-1]} for day in days}
    for kind in KINDS[1:-1]:
        for row in records[kind]:
            ledger[row["day"]][kind].append(row["key"])
    return dict(
        side=side,
        version=_identifier(version),
        business_eligible=False,
        plan_hash=digest(plan),
        workload_hash=digest(workload),
        records=records,
        ledger_keys=ledger,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("workload", type=Path)
    parser.add_argument("side", choices=("old", "new"))
    parser.add_argument("version")
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        payload = export(
            json.loads(args.plan.read_bytes(), object_pairs_hook=_unique),
            json.loads(args.workload.read_bytes(), object_pairs_hook=_unique),
            args.side,
            args.version,
        )
        content = canonical(payload) + "\n"
        fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
    except (sqlite3.Error, OSError, KeyError, ValueError, TypeError) as exc:
        print(json.dumps(dict(status="blocked", error=type(exc).__name__)))
        return 1
    print(
        json.dumps(
            dict(
                side=args.side,
                business_eligible=False,
                digest=digest(payload),
                counts={k: len(v) for k, v in payload["records"].items()},
            )
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
