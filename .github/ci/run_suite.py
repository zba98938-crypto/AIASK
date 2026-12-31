"""Run one P9 job and publish counts and diagnostic case IDs, never raw output."""

from datetime import datetime, timezone
import argparse
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET


def counts(xml):
    suites = list(ET.parse(xml).iter("testsuite"))
    fields = ("tests", "failures", "errors", "skipped")
    result = {key: sum(int(s.attrib[key]) for s in suites) for key in fields}
    result["passed"] = result["tests"] - sum(result[k] for k in fields[1:])
    if not result["tests"] or min(result.values()) < 0:
        raise ValueError("invalid_junit_counts")
    return result


def run(package, directory):
    root = Path.cwd()
    cwd = root
    if package == "probes":
        expected = [package]
        command = [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-c",
            "pytest.ini",
            "-p",
            "no:cacheprovider",
            "-q",
            "packages/strategy-factory/tests/phase_zero/probes.py",
            "--junit-xml=" + str(directory / "probes.xml"),
        ]
    elif package in ("root", "order"):
        expected = ["root"] if package == "root" else ["forward", "reverse"]
        command = [
            "make",
            "test-" + package,
            "PY=" + sys.executable,
            "TEST_REPORTS=" + str(directory),
            "ORDER_JOB=separate",
        ]
    else:
        expected = [package]
        cwd = root / "packages" / package
        command = [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            "tests",
            "--junit-xml=" + str(directory / (package + ".xml")),
        ]
    result = dict(
        package=package,
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        commit=os.getenv("GITHUB_SHA"),
        run_id=os.getenv("GITHUB_RUN_ID"),
        attempt=os.getenv("GITHUB_RUN_ATTEMPT"),
        start=datetime.now(timezone.utc).isoformat(),
        suites={},
        missing=[],
    )
    try:
        status = subprocess.run(command, cwd=cwd, check=False).returncode
    except OSError:
        status = 127
    for name in expected:
        try:
            result["suites"][name] = counts(directory / (name + ".xml"))
        except (KeyError, OSError, ET.ParseError, ValueError):
            result["missing"].append(name)
    bad = result["missing"] or any(
        s["failures"] or s["errors"] for s in result["suites"].values()
    )
    if package == "probes":
        sys.path.insert(
            0,
            str(
                Path(__file__).resolve().parents[2] / "packages/strategy-factory/tests"
            ),
        )
        try:
            from phase_zero.signoff import diagnostic_report

            report = diagnostic_report(directory / "probes.xml")
            actual = report["counts"]
            if result["suites"]["probes"] != dict(
                tests=actual["passed"] + actual["failed"],
                passed=actual["passed"],
                failures=actual["failed"],
                errors=0,
                skipped=0,
            ):
                raise ValueError("inconsistent_diagnostic_counts")
            result["diagnostics"] = report
        except (
            ImportError,
            KeyError,
            OSError,
            ET.ParseError,
            ValueError,
            StopIteration,
        ):
            result["diagnostics"] = dict(
                gate="blocked", error="invalid_diagnostic_report"
            )
            bad = True
        finally:
            sys.path.pop(0)
    result.update(
        end=datetime.now(timezone.utc).isoformat(),
        test_exit_code=status,
        exit_code=status or int(bool(bad)),
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "package",
        choices=[
            "root",
            "order",
            "probes",
            *[p.name for p in Path("packages").iterdir() if (p / "tests").is_dir()],
        ],
    )
    parser.add_argument("--output", type=Path, default=Path("suite-result.json"))
    args = parser.parse_args()
    with TemporaryDirectory() as work:
        result = run(args.package, Path(work).resolve())
    with args.output.open("x", encoding="utf-8") as output:
        print(json.dumps(result, indent=2), file=output)
    raise SystemExit(result["exit_code"])
