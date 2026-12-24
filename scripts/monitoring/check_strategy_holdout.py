#!/usr/bin/env python3
"""Read-only persisted-seal maturity audit, with optional explicit OOS replay.

Writes immutable evidence files only; never updates the database or admission.
Use a fresh interpreter with the source version frozen in the seal.
"""
from __future__ import annotations

import argparse
import asyncio
import json


import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _integration_paths import inject_source_paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--seal-id", required=True)
    parser.add_argument("--evidence-dir", required=True)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    inject_source_paths(Path(__file__).resolve().parents[2])
    from strategy_factory.api.holdout import evaluate_sealed_holdout

    result = asyncio.run(evaluate_sealed_holdout(args.db, args.seal_id, args.evidence_dir, replay=args.replay))
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if result["status"] == "unavailable" else 0


if __name__ == "__main__":
    raise SystemExit(main())
