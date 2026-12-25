"""Read-only audit of the shipped core, market, vector and factory schema versions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..infrastructure.factory_schema import audit_full_schema


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="SQLite file to open read-only")
    args = parser.parse_args(argv)
    report = audit_full_schema(args.db)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
