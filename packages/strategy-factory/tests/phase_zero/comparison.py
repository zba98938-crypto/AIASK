"""Compare both P0 inventories to two P9 runs without inferring sign-off."""

import argparse
import csv
import json
import re
from pathlib import Path

from .signoff import cases, digest, inventory, load, summarize

# The first archive covered only these findings, including shared cases.
INITIAL = set("D01 D02 D04 D07 D14 O02 O04 O05 O11 O12 O13 O15 O16 O17 O19".split())


def _historical(folder, expected):
    manifest = json.loads((folder / "manifest.json").read_bytes())
    if manifest["phase"] != "P0" or not re.fullmatch(
        "[a-f0-9]{40}", manifest["commit"]
    ):
        raise ValueError("invalid_p0_manifest")
    results = []
    for name in ("base-probes.xml", "current-probes.xml"):
        file = folder / name
        if digest(file) != manifest["files"][name]:
            raise ValueError("p0_input_changed")
        measured = cases(file)
        if measured.keys() != expected:
            raise ValueError("unexpected_historical_cases")
        results.append(measured)
    return manifest["commit"], *results


def _current(file, version, plan):
    job = json.loads(file.read_bytes())
    if job["package"] != "probes" or not job["python"].startswith(version + "."):
        raise ValueError("unexpected_probe_job")
    report = job["diagnostics"]
    failed = {name for row in report["findings"].values() for name in row["failed"]}
    results = {name: name in failed for name in plan}
    expected = dict(
        tests=len(plan),
        passed=len(plan) - len(failed),
        failures=len(failed),
        errors=0,
        skipped=0,
    )
    if (
        report != summarize(plan, results)
        or job["suites"] != {"probes": expected}
        or job["missing"]
        or job["test_exit_code"] != int(bool(failed))
        or job["exit_code"] != job["test_exit_code"]
    ):
        raise ValueError("invalid_probe_job")
    return results


def _ratio(measured, names):
    tested = [name for name in names if name in measured]
    if not tested:
        return "not_measured"
    return f"{sum(not measured[name] for name in tested)}/{len(tested)}"


def compare(initial, expanded, py312, py313, output):
    plan = inventory()
    runs = {}
    first = {name for name, ids in plan.items() if INITIAL.issuperset(ids)}
    if len(first) != 30:
        raise ValueError("initial_inventory_changed")
    base, runs["initial_base"], runs["initial_worktree"] = _historical(initial, first)
    commit, runs["expanded_base"], runs["expanded_worktree"] = _historical(
        expanded, plan.keys()
    )
    if base != commit:
        raise ValueError("baseline_commit_changed")
    runs["py312"] = _current(py312, "3.12", plan)
    runs["py313"] = _current(py313, "3.13", plan)
    rows = []
    for issue in load():
        names = [name for name, ids in plan.items() if issue["id"] in ids]
        rows.append(
            dict(
                id=issue["id"],
                priority=issue["priority"],
                problem=issue["problem"],
                **{k: _ratio(v, names) for k, v in runs.items()},
                diagnostics=" ".join(names),
                gate="blocked",
            )
        )
    summary = dict(
        gate="blocked",
        baseline_commit=base,
        sources={
            "initial": digest(initial / "manifest.json"),
            "expanded": digest(expanded / "manifest.json"),
            "py312": digest(py312),
            "py313": digest(py313),
        },
        counts={
            k: dict(tests=len(v), failed=sum(map(bool, v.values())))
            for k, v in runs.items()
        },
    )
    output.mkdir(mode=0o700)
    matrix = output / "issue-matrix.csv"
    with matrix.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary["matrix_sha256"] = digest(matrix)
    (output / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("initial", "expanded", "py312", "py313", "output"):
        parser.add_argument(name, type=Path)
    report = compare(**vars(parser.parse_args()))
    print(json.dumps(report["counts"]))
    raise SystemExit(
        int(any(report["counts"][k]["failed"] for k in ("py312", "py313")))
    )
