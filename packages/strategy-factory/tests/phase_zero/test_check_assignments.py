import csv
import json
import pytest
from .check_assignments import IDS, MATERIALS, check


def write(path, rows, local=False):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            ("问题编号", "逐项主责", "备份", "独立复核")
            if local
            else ("id", "assignee", "backup", "reviewer")
        )
        writer.writerows(rows)


def test_crosscheck(tmp_path):
    roster = tmp_path / "owners.csv"
    matrix = tmp_path / "issue-matrix.csv"
    rows = [[key, "sample-a", "sample-b", "sample-c"] for key in sorted(IDS)]
    write(roster, rows, True)
    write(matrix, rows[::-1])
    assert len(check(roster, tmp_path)["missing_materials"]) == 10
    for name in MATERIALS:
        if name != matrix.name:
            (tmp_path / name).write_text("fixture")
    report = check(roster, tmp_path)
    assert (
        report["matched_assignments"] == 34
        and not report["approval_checked"]
        and not report["missing_materials"]
    )
    rows[0][-1] = "ＳＡＭＰＬＥ-A "
    rows[1][1] = "待定"
    write(roster, rows[:-1], True)
    report = check(roster, tmp_path)
    assert report["issues"] == {
        "D01": ["roster.conflict", "mismatch"],
        "D02": ["roster.assignee", "mismatch"],
        "O20": ["roster.missing"],
    }
    assert "sample" not in json.dumps(report)
    write(roster, rows + [rows[0]], True)
    with pytest.raises(ValueError, match="duplicate"):
        check(roster, tmp_path)


def test_scope_requires_bound_offline_review(tmp_path):
    import hashlib
    from .applicability import LEGACY, declarations, reviewed_scope

    review = tmp_path / "reviewer-signoff.md"
    review.write_text(LEGACY)
    matrix = tmp_path / "issue-matrix.csv"
    matrix.write_text("synthetic")
    data = dict(
        phase="P0",
        gate="blocked",
        files={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (review, matrix)
        },
    )

    def scope():
        (tmp_path / "manifest.json").write_text(json.dumps(data))
        return reviewed_scope(tmp_path)

    assert scope() == set(declarations())
    data["applicability"] = declarations()
    assert scope() == set(declarations())
    data["applicability"]["schema-before.json"]["reason"] = ""
    assert len(scope()) == 3 and "schema-before.json" not in scope()
    data["files"]["schema-after.json"] = "missing"
    assert len(scope()) == 2
    data["phase"] = "P1"
    assert not scope()
    data["phase"] = "P0"
    review.write_text(LEGACY + "changed")
    assert not scope()


def test_cli_rejects_modified_evidence(tmp_path, monkeypatch, capsys):
    import hashlib
    from .check_assignments import main

    roster = tmp_path / "owners.csv"
    rows = [[key, "sample-a", "sample-b", "sample-c"] for key in sorted(IDS)]
    write(roster, rows, True)
    write(tmp_path / "issue-matrix.csv", rows)
    files = {}
    for name in (*MATERIALS[1:], "diagnostic.log"):
        path = tmp_path / name
        if not path.exists():
            path.write_text("fixture")
        files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = tmp_path / "manifest.json"

    def freeze():
        manifest.write_text(json.dumps(dict(phase="P0", gate="blocked", files=files)))

    freeze()
    monkeypatch.setattr("sys.argv", ["check", str(roster), str(tmp_path)])
    assert main() == 0
    capsys.readouterr()
    evidence = tmp_path / "commands.txt"
    evidence.write_text("changed")
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["integrity_errors"] == {
        "digest_mismatch": 1
    }
    evidence.write_text("fixture")
    del files["commands.txt"]
    freeze()
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["integrity_errors"] == {
        "unlisted_material": 1
    }
    (tmp_path / "diagnostic.log").unlink()
    files["../private-name"] = "0" * 64
    freeze()
    assert main() == 1
    output = capsys.readouterr().out
    assert "private-name" not in output
    assert json.loads(output)["integrity_errors"] == {
        "unlisted_material": 1,
        "missing_file": 1,
        "invalid_entry": 1,
    }
    manifest.write_text('{"phase":"P0","files":{},"files":{}}')
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["integrity_errors"] == {
        "invalid_manifest": 1
    }
