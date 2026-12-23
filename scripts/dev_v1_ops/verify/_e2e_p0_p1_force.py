#!/usr/bin/env python3
"""Retain the old five-step check, including both intake toggle states."""

from argparse import Namespace
from pathlib import Path
import sys


def main() -> int:
    scripts = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(scripts / "ops"))
    from run_dev_v1_ops import cmd_verify

    return cmd_verify(Namespace())


if __name__ == "__main__":
    raise SystemExit(main())
