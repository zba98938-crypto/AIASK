from . import registry
import pytest


def test_registry_contract():
    rows = registry.load()
    assert {r["id"] for r in rows} == {
        f"{k}{n:02}" for k, m in (("D", 14), ("O", 20)) for n in range(1, m + 1)
    }
    assert len(rows) == 34
    for row in rows:
        assert row["priority"] in {"P0", "P1", "P2"}
        assert row["owner"] and row["expected"] and row["followup"] and row["task"]
        assert (registry.ROOT / row["code"]).is_file()
        assert (registry.ROOT / row["existing"]).is_file()


def test_duplicates_and_missing():
    rows = registry.load()
    for invalid in (
        rows[:-1],
        rows + [rows[0]],
        [dict(rows[0], followup="")] + rows[1:],
    ):
        with pytest.raises(ValueError):
            registry.validate(invalid)


def test_diagnostic_integrity(tmp_path):
    from .signoff import cases, belongs

    path = tmp_path / "report.xml"
    for value in ("<error/>", "<skipped/>", "</testcase><testcase name='case'>"):
        path.write_text(
            f"<testsuite><testcase name='case'>{value}</testcase></testsuite>"
        )
        with pytest.raises(ValueError):
            cases(path)
    rows = registry.load()
    assert [
        r["id"] for r in rows if belongs(r, "test_O11_O12_settle[interrupted]")
    ] == ["O11"]
    assert [r["id"] for r in rows if belongs(r, "test_O15_O17_events[scope]")] == [
        "O17"
    ]


def test_all_findings_have_diagnostics():
    from .signoff import belongs

    rows = registry.load()
    assert [r["id"] for r in rows if r["probe"] == "-"] == []
    assert [
        r["id"] for r in rows if belongs(r, "test_O11_O12_settle[interrupted]")
    ] == ["O11"]
    assert [r["id"] for r in rows if belongs(r, "test_O11_O12_settle[buy]")] == [
        "D04",
        "O12",
    ]


def test_research_boundaries():
    from .research import assess

    valid = dict(
        stable=True,
        h5=40,
        h10=25,
        lcb5=-0.02,
        lcb10=0.01,
        sharpe=0.01,
        ic=0.02,
        windows=[(1, 5, 1), (6, 10, 1)],
    )
    assert assess(valid) == "met"
    for k, v in [
        ("h5", 39),
        ("h10", 24),
        ("lcb5", -0.021),
        ("lcb10", 0),
        ("sharpe", 0),
        ("ic", -0.02),
        ("windows", [(1, 5, 1), (5, 10, 1)]),
    ]:
        assert assess({**valid, k: v}) == "not_met"
    for v in [None, float("nan"), 0, 0.001]:
        assert assess({**valid, "ic": v}) == "unmeasurable"


def test_roster_rejects_conflicts_and_missing_rows(tmp_path):
    import csv
    from .registry import assign

    rows = registry.load()
    path = tmp_path / "roster.csv"

    def save(records):
        with path.open("w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["id", "assignee", "backup", "reviewer"])
            writer.writerows(records)

    entries = [[r["id"], "A", "B", "C"] for r in rows]
    for invalid in (
        entries[:-1],
        entries + [entries[0]],
        entries[:-1] + [["O20", "A", "B", "A"]],
        entries[:-1] + [["O20", "A", "", "C"]],
    ):
        save(invalid)
        with pytest.raises(ValueError):
            assign(rows, path)
    save(entries)
    assign(rows, path)
    assert all(
        r["reviewer"] == "C" and r["backup"] == "B" and r["assignee"] == "A"
        for r in rows
    )


def test_invalid_diagnostic_is_not_a_business_failure(tmp_path):
    from .signoff import cases

    path = tmp_path / "unexpected.xml"
    path.write_text(
        '<testsuite><testcase name="test_O03_fixture"><failure message="TypeError: bad argument">TypeError: bad argument</failure></testcase></testsuite>'
    )
    with pytest.raises(ValueError):
        cases(path)


def test_frozen_inventory_identifies_all_diagnostics(tmp_path):
    from .signoff import diagnostic_report, inventory

    plan = inventory()
    assert len(plan) == 52
    assert {item for ids in plan.values() for item in ids} == {
        row["id"] for row in registry.load()
    }
    path = tmp_path / "results.xml"
    names = list(plan)
    cases = [f'<testcase name="{name}"/>' for name in names]

    def write(parts):
        path.write_text("<testsuite>" + "".join(parts) + "</testsuite>")

    write(cases)
    data = diagnostic_report(path)
    assert len(data["findings"]) == 34
    assert data["counts"] == {"passed": 52, "failed": 0}
    assert data["findings"]["O11"]["passed"] == 2
    assert data["findings"]["O12"]["passed"] == 3
    assert data["gate"] == "blocked"
    for changed in [
        cases[1:],
        cases + [cases[0]],
        cases[:-1] + ['<testcase name="test_D05_other"/>'],
        [cases[0].replace("/>", "><skipped/></testcase>")] + cases[1:],
    ]:
        write(changed)
        with pytest.raises(ValueError):
            diagnostic_report(path)
    write(
        [
            cases[0].replace(
                "/>", '><failure message="assert False, sensitive"/></testcase>'
            )
        ]
        + cases[1:]
    )
    failed = diagnostic_report(path)
    assert failed["counts"] == {"passed": 51, "failed": 1}
    assert "sensitive" not in str(failed)
    assert failed["findings"][plan[names[0]][0]]["failed"] == [names[0]]


def test_reassigned_probe_requires_review(tmp_path):
    from .signoff import inventory
    from pathlib import Path

    original = Path(__file__).with_name("diagnostics.csv").read_text()
    path = tmp_path / "inventory.csv"
    for altered in (
        original.replace("D04 O12", "O12"),
        original.replace("O11 O12", "O11 O12 O12"),
        original + original.splitlines()[1] + "\n",
    ):
        assert altered != original
        path.write_text(altered)
        with pytest.raises(ValueError):
            inventory(path)


def test_local_roster_projection(tmp_path):
    import csv
    import subprocess
    import sys
    from .check_assignments import read

    src = tmp_path / "input.csv"
    out = tmp_path / "roster.csv"
    rows = registry.load()
    original = [dict(row) for row in rows]

    def prepare(last):
        with src.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                ["问题编号", "共同项目负责人一", "逐项主责", "备份", "独立复核"]
            )
            for record in reversed(rows):
                writer.writerow(
                    [
                        record["id"],
                        "excluded-field",
                        "One",
                        "Two",
                        last if record["id"] == "D01" else "Three",
                    ]
                )

    def run():
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(registry.Path(__file__).with_name("roster.py")),
                str(src),
                str(out),
            ],
            capture_output=True,
        )

    for value in ("ＯＮＥ", "pending", "未分配", "待指定", "Ｎ／Ａ", ""):
        prepare(value)
        with pytest.raises(ValueError):
            registry.assign(rows, src)
        assert rows == original
        assert run().returncode == 1 and not out.exists()
    prepare("Three")
    assert run().returncode == 0
    assert "excluded-field" not in out.read_text()
    assert read(src) == read(out)
    registry.assign(rows, out)
    assert all(
        r["assignee"] == "One" and r["backup"] == "Two" and r["reviewer"] == "Three"
        for r in rows
    )
    assert run().returncode == 1
