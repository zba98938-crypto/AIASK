"""Compare P0 appointment records with a frozen pack without exposing names."""

import argparse
import csv
import hashlib
import re
from collections import Counter
import json
from pathlib import Path


if __package__:
    from .applicability import reviewed_scope
    from .roster import IDS, ROLES, read
else:
    from applicability import reviewed_scope
    from roster import IDS, ROLES, read

MATERIALS = (
    "manifest.json",
    "environment.json",
    "issue-matrix.csv",
    "commands.txt",
    "test-summary.txt",
    "schema-before.json",
    "schema-after.json",
    "object-lineage.jsonl",
    "diff-classification.md",
    "rollback-rehearsal.md",
    "reviewer-signoff.md",
)


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate manifest key")
    return result


def integrity(pack, excluded):
    manifest = pack / "manifest.json"
    if manifest.is_symlink() or not manifest.is_file():
        return {"invalid_manifest": 1}
    try:
        data = json.loads(
            manifest.read_text(encoding="utf-8"), object_pairs_hook=_unique
        )
    except ValueError:
        return {"invalid_manifest": 1}
    if (
        not isinstance(data, dict)
        or data.get("phase") != "P0"
        or not isinstance(data.get("files"), dict)
    ):
        return {"invalid_manifest": 1}
    files = data["files"]
    errors = Counter()
    for name in set(MATERIALS[1:]) - excluded - files.keys():
        errors["unlisted_material"] += 1
    for name, expected in files.items():
        if (
            not name
            or name in {".", "..", "manifest.json"}
            or Path(name).name != name
            or chr(0) in name
            or chr(92) in name
            or not isinstance(expected, str)
            or not re.fullmatch("[0-9a-f]{64}", expected)
        ):
            errors["invalid_entry"] += 1
            continue
        path = pack / name
        if path.is_symlink() or not path.is_file():
            errors["missing_file"] += 1
            continue
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            errors["digest_mismatch"] += 1
    return dict(errors)


def check(roster, pack):
    if any((pack / name).is_symlink() for name in MATERIALS):
        raise ValueError("linked material")
    sources = {"roster": read(roster), "matrix": read(pack / "issue-matrix.csv")}
    issues = {}
    for key in sorted(IDS):
        errors = []
        for label, records in sources.items():
            if key not in records:
                errors.append(label + ".missing")
                continue
            people = records[key]
            errors.extend(
                label + "." + role for role, name in zip(ROLES, people) if not name
            )
            filled = list(filter(None, people))
            if len(set(filled)) != len(filled):
                errors.append(label + ".conflict")
        if (
            all(key in table for table in sources.values())
            and sources["roster"][key] != sources["matrix"][key]
        ):
            errors.append("mismatch")
        if errors:
            issues[key] = errors
    excluded = reviewed_scope(pack)
    absent = [
        name
        for name in MATERIALS
        if not (pack / name).is_file() or not (pack / name).stat().st_size
    ]
    return {
        "expected": len(IDS),
        "matched_assignments": len(IDS) - len(issues),
        "issues": issues,
        "missing_materials": [name for name in absent if name not in excluded],
        "not_applicable": [name for name in absent if name in excluded],
        "integrity_errors": integrity(pack, excluded),
        "approval_checked": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roster", type=Path)
    parser.add_argument("pack", type=Path)
    args = parser.parse_args()
    try:
        report = check(args.roster, args.pack)
    except (OSError, ValueError, csv.Error):
        print(json.dumps({"error": "invalid_or_unreadable_input"}))
        return 2
    print(json.dumps(report, indent=2))
    return int(
        bool(
            report["issues"]
            or report["missing_materials"]
            or report["integrity_errors"]
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
