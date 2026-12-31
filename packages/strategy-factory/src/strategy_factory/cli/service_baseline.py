"""Measure P9 service evidence from an offline snapshot and a frozen JSON plan."""

import argparse
import json
from pathlib import Path
import sqlite3

from ..application.service_baseline import baseline
from ..contracts.evidence import canonical
from .upgrade_factory_schema import _read


def measure(path, plan, expected_hash, as_of, incidents=None):
    with _read(path) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return baseline(db, plan, expected_hash, as_of, incidents)


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate_plan_key")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--incidents", type=Path)
    args = parser.parse_args(argv)
    try:
        plan = json.loads(args.plan.read_bytes(), object_pairs_hook=_unique)
        incidents = (
            json.loads(args.incidents.read_bytes(), object_pairs_hook=_unique)
            if args.incidents
            else {}
        )
        result = canonical(
            measure(args.snapshot, plan, args.digest, args.as_of, incidents)
        )
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
    ) as exc:
        print(
            canonical(dict(status="blocked", error=type(exc).__name__, compliant=None))
        )
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
