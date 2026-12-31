"""Shared P0 assignment parsing and minimal export."""

import csv
import sys
from pathlib import Path
from unicodedata import normalize

IDS = {
    f"{prefix}{n:02}"
    for prefix, total in [("D", 14), ("O", 20)]
    for n in range(1, total + 1)
}
ROLES = ("assignee", "backup", "reviewer")
LOCAL = ("逐项主责", "备份", "独立复核")


def identity(value):
    key = normalize("NFKC", value).strip().casefold()
    if key.startswith(("待", "未指派", "未分配")) or key in {
        "",
        "unknown",
        "pending",
        "tbd",
        "n/a",
        "none",
        "-",
    }:
        return ""
    return key


def records(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        header = reader.fieldnames or []
        if len(header) != len(set(header)):
            raise ValueError("duplicate columns")
        if set(("问题编号", *LOCAL)) & set(header) and set(("id", *ROLES)) & set(
            header
        ):
            raise ValueError("ambiguous roster columns")
        if set(("问题编号", *LOCAL)) <= set(header):
            key, roles = "问题编号", LOCAL
        elif set(("id", *ROLES)) <= set(header):
            key, roles = "id", ROLES
        else:
            raise ValueError("invalid columns")
        result = {}
        for row in reader:
            if (
                None in row
                or None in row.values()
                or row[key] not in IDS
                or row[key] in result
            ):
                raise ValueError("invalid or duplicate record")
            result[row[key]] = tuple(row[r].strip() for r in roles)
        return result


def read(path):
    return {key: tuple(map(identity, values)) for key, values in records(path).items()}


def validated(path):
    rows = records(path)
    if rows.keys() != IDS:
        raise ValueError("incomplete roster")
    for key, values in rows.items():
        people = set(map(identity, values))
        if "" in people or len(people) != len(ROLES):
            raise ValueError(f"missing or conflicting assignment {key}")
    return rows


def export(source, target):
    rows = validated(source)
    with target.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("id", *ROLES))
        for key in sorted(rows):
            writer.writerow((key, *rows[key]))


if __name__ == "__main__":
    try:
        export(Path(sys.argv[1]), Path(sys.argv[2]))
    except (ValueError, OSError, csv.Error, IndexError):
        sys.exit("Cannot prepare P0 roster. Check assignments and output location.")
