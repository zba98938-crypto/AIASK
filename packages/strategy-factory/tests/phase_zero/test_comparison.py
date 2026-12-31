import csv
import json

import pytest

from . import signoff


def history(path, names):
    path.mkdir()
    cases = [f'<testcase name="{name}"/>' for name in names]
    base = cases[:]
    base[0] = base[0].replace("/>", '><failure message="assert hidden"/></testcase>')
    hashes = {}
    for name, parts in (("base", base), ("current", cases)):
        xml = path / f"{name}-probes.xml"
        xml.write_text("<testsuite>" + "".join(parts) + "</testsuite>")
        hashes[xml.name] = signoff.digest(xml)
    (path / "manifest.json").write_text(
        json.dumps(dict(phase="P0", commit="a" * 40, files=hashes))
    )


@pytest.fixture
def source(tmp_path):
    names = list(signoff.inventory())
    initial = [
        n
        for n in names
        if n.startswith(
            (
                "test_D01_",
                "test_D02_",
                "test_D07_",
                "test_D14_",
                "test_O02_",
                "test_O05_",
                "test_O11_",
                "test_O13_",
                "test_O15_",
                "test_O16_",
                "test_O19_",
            )
        )
    ]
    history(tmp_path / "initial", initial)
    history(tmp_path / "expanded", names)
    report = signoff.diagnostic_report(tmp_path / "expanded/current-probes.xml")
    for version in ("3.12", "3.13"):
        result = dict(
            package="probes",
            python=version + ".0",
            test_exit_code=0,
            exit_code=0,
            suites=dict(
                probes=dict(tests=52, passed=52, errors=0, skipped=0, failures=0)
            ),
            missing=[],
            diagnostics=report,
        )
        (tmp_path / version).write_text(json.dumps(result))
    return [tmp_path / key for key in ("initial", "expanded", "3.12", "3.13", "report")]


def test_compare_separates_unmeasured_and_shared_cases(source):
    from .comparison import compare

    summary = compare(*source)
    assert summary["gate"] == "blocked" and summary["baseline_commit"] == "a" * 40
    assert summary["counts"]["expanded_base"] == dict(tests=52, failed=1)
    with (source[-1] / "issue-matrix.csv").open(encoding="utf-8-sig") as stream:
        rows = {r["id"]: r for r in csv.DictReader(stream)}
    assert len(rows) == 34
    assert (
        rows["D01"]["initial_base"] == "0/1"
        and rows["D01"]["initial_worktree"] == "1/1"
    )
    assert rows["O20"]["initial_base"] == "not_measured"
    assert rows["O11"]["py312"] == "2/2" and rows["O12"]["py313"] == "3/3"
    assert all("hidden" not in p.read_text() for p in source[-1].iterdir())
    with pytest.raises(FileExistsError):
        compare(*source)


@pytest.mark.parametrize(
    "error",
    ["damaged", "swapped", "wrong_runtime", "unmapped", "missing", "commit", "stale"],
)
def test_invalid_comparison_leaves_no_success_report(source, error):
    from .comparison import compare

    initial, expanded, left, right, out = source
    if error == "damaged":
        (initial / "base-probes.xml").write_text(
            (initial / "current-probes.xml").read_text()
        )
    elif error == "swapped":
        path = initial / "manifest.json"
        meta = json.loads(path.read_text())
        for name in meta["files"]:
            xml = initial / name
            xml.write_text(
                xml.read_text().replace("test_O13_resume", "test_O20_observe_shards")
            )
            meta["files"][name] = signoff.digest(xml)
        path.write_text(json.dumps(meta))
    elif error == "wrong_runtime":
        right.write_bytes(left.read_bytes())
    elif error == "commit":
        path = expanded / "manifest.json"
        path.write_text(path.read_text().replace("a" * 40, "b" * 40))
    else:
        data = json.loads(right.read_text())
        if error == "unmapped":
            data["diagnostics"]["findings"]["O12"]["cases"].pop()
        elif error == "missing":
            data["diagnostics"]["findings"].pop("O12")
        else:
            data["diagnostics"]["probes_sha256"] = "0" * 64
        right.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        compare(*source)
    assert not out.exists()
