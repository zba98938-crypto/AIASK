"""Recompute a rehearsal from frozen inputs. Never signs or promotes a strategy."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from ..application.cohort_review import evaluate
from ..contracts.evidence import canonical, digest


def _write(path, data):
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False)
        + "\n",
        encoding="utf-8",
    )


def _table(path, rows, batch_id):
    fields = list(dict.fromkeys(k for r in rows for k in r if k != "batch_id"))
    if not fields:
        fields = {
            "accepted": [
                "group",
                "candidate_id",
                "version",
                "account",
                "contract_version",
                "evidence_checksums",
            ],
            "comparisons": [
                "left",
                "right",
                "common",
                "left_invested_days",
                "right_invested_days",
                "overlap",
                "correlation",
                "joint_loss",
                "reason",
            ],
            "checks": [
                "candidate_id",
                "version",
                "group",
                "check",
                "verdict",
                "records",
            ],
            "continuity": [
                "group",
                "status",
                "baseline_batch",
                "historically_known",
                "first_qualified_at",
                "reasons",
            ],
        }[path.stem]
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["batch_id", *fields])
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    **{
                        k: canonical(v) if isinstance(v, (dict, list)) else v
                        for k, v in row.items()
                    },
                    "batch_id": batch_id,
                }
            )
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_archive_key")
    return result


def _load(path):
    return json.loads(path.read_bytes(), object_pairs_hook=_unique)


def _history(package, previous):
    original = _load(previous / "inputs.json")
    count = len(original["batches"])
    if not count <= len(package["batches"]) <= count + 1:
        raise ValueError("invalid_batch_extension")
    if digest(original) != digest(
        dict(package, batches=package["batches"][:count], revoked=original["revoked"])
    ):
        raise ValueError("frozen_history_mismatch")
    if not set(original["revoked"]).issubset(package["revoked"]):
        raise ValueError("revocation_removed")
    summary = _load(previous / "summary.json")
    revisions = summary.get("revisions", [])
    # Prior archives could only revise an unchanged list of batches.
    sizes = summary.get("revision_sizes", [count] * len(revisions))
    if (
        not isinstance(sizes, list)
        or len(sizes) != len(revisions)
        or any(type(n) is not int or not 1 <= n <= count for n in sizes)
        or any(b - a not in (0, 1) for a, b in zip(sizes, [*sizes[1:], count]))
    ):
        raise ValueError("invalid_revision_sizes")
    # Replay each recorded revision so even a rehashed decision cannot change
    # the comparison baseline for the next revocation.
    decisions = {}
    with TemporaryDirectory() as work:
        for i, (revoked, size) in enumerate(
            zip([*revisions, original["revoked"]], [*sizes, count])
        ):
            if i and not set(revisions[i - 1]).issubset(revoked):
                raise ValueError("revocation_removed")
            folder = Path(work) / str(i)
            rebuilt, decisions = _render(
                dict(original, batches=original["batches"][:size], revoked=revoked),
                folder,
                decisions,
                revisions[:i],
                sizes[:i],
            )
        if digest(rebuilt) != digest(summary):
            raise ValueError("archive_summary_mismatch")
        for key, decision in decisions.items():
            if digest(_load(previous / key / "decision.json")) != digest(decision):
                raise ValueError("archive_decision_mismatch")
            for name, checksum in decision["files"].items():
                if (
                    hashlib.sha256((previous / key / name).read_bytes()).hexdigest()
                    != checksum
                ):
                    raise ValueError("archive_table_mismatch")
    return decisions, [*revisions, original["revoked"]], [*sizes, count]


def archive(package, output, previous=None):
    prior, revisions, sizes = _history(package, previous) if previous else ({}, [], [])
    summary, _ = _render(package, output, prior, revisions, sizes)
    return summary


def _render(package, output, prior, revisions, sizes):
    # Match the deterministic key order in archived JSON when rendering CSV.
    package = json.loads(canonical(package))
    revoked = package["revoked"]
    if (
        not isinstance(revoked, list)
        or any(
            not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v)
            for v in revoked
        )
        or len(set(revoked)) != len(revoked)
    ):
        raise ValueError("invalid_revocations")
    batches = package["batches"]
    if not 1 <= len(batches) <= 3:
        raise ValueError("expected_one_to_three_batches")
    reports = []
    for data in batches:
        key = data["manifest"]["batch_id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", key):
            raise ValueError("invalid_batch_id")
        report = evaluate(**data, history=reports, revoked=package["revoked"])
        if key in prior:
            old = prior[key]
            current = report["decision"]
            before, after = old["continuity_status"], current["continuity_status"]
            prior_groups, now = (
                set(old["qualified_groups"]),
                set(current["qualified_groups"]),
            )
            current.update(
                removed_groups=sorted(prior_groups - now),
                added_groups=sorted(now - prior_groups),
                continuity_changes={
                    g: {"from": before.get(g), "to": after.get(g)}
                    for g in sorted(before.keys() | after.keys())
                    if before.get(g) != after.get(g)
                },
                supersedes=digest(old),
                qualified_change=report["decision"]["qualified"] - old["qualified"],
            )
        reports.append(report)
    output.mkdir(mode=0o700)
    _write(output / "inputs.json", package)
    decisions = []
    for report in reports:
        decision = report["decision"]
        key = decision["batch_id"]
        folder = output / key
        folder.mkdir(mode=0o700)
        files = {
            name + ".csv": _table(folder / (name + ".csv"), rows, key)
            for name, rows in report.items()
            if name != "decision"
        }
        decision.update(
            files=files, input_hash=digest(package), predecessors=list(decisions)
        )
        _write(folder / "decision.json", decision)
        decisions.append(digest(decision))
    summary = dict(
        decisions=decisions,
        engineering_pass=len(reports) == 3
        and all(r["decision"]["engineering_pass"] for r in reports),
        business_status="blocked",
        business_accepted=0,
        mode="rehearsal",
    )
    if revisions:
        summary["revisions"] = revisions
        if any(n != len(batches) for n in sizes):
            summary["revision_sizes"] = sizes
    _write(output / "summary.json", summary)
    return summary, {r["decision"]["batch_id"]: r["decision"] for r in reports}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args(argv)
    try:
        summary = archive(
            _load(args.input),
            args.output,
            args.previous,
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        OverflowError,
    ) as exc:
        print(canonical(dict(business_status="blocked", error=str(exc))))
        return 1
    print(canonical(summary))
    return 0 if summary["engineering_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
