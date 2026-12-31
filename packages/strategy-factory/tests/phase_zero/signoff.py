"""Generate a reproducible P0 review pack, without approving unresolved findings."""

import csv
import hashlib
import json
import platform
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

if __package__:
    from .applicability import declarations
else:
    from applicability import declarations

if __package__:
    from .registry import ROOT, PLAN, REVIEW, load, assign
else:
    from registry import ROOT, PLAN, REVIEW, load, assign


def cases(path):
    result = {}
    for node in ET.parse(path).iter("testcase"):
        key = node.get("name")
        if (
            not key
            or node.find("error") is not None
            or node.find("skipped") is not None
            or key in result
        ):
            raise ValueError(f"invalid diagnostic case {key}")
        failure = node.find("failure")
        result[key] = failure.get("message", "failure") if failure is not None else ""
        if failure is not None and not (
            result[key].startswith(("assert ", "AssertionError:"))
            or (
                key == "test_D01_calendar"
                and result[key] == "Failed: Missing verified coverage for 2027"
            )
        ):
            raise ValueError(
                f"unexpected diagnostic exception {key}: {result[key][:120]}"
            )
    if not result:
        raise ValueError("empty report")
    return result


def belongs(row, name):
    probe = row["probe"]
    if not name.startswith("test_" + probe + "_"):
        return False
    param = name.partition("[")[2].rstrip("]")
    if probe == "O11_O12":
        return param == "control" or (
            param == "interrupted" if row["id"] == "O11" else param in ("buy", "sell")
        )
    if probe == "O15_O17":
        return param == "on_time" or (param == "scope") == (row["id"] == "O17")
    return True


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


INVENTORY = Path(__file__).with_name("diagnostics.csv")


def inventory(path=INVENTORY):
    """Bind test names and their many-to-many issue mapping to the expanded P0 run."""
    rows = load()
    frozen = {}
    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames != ["case", "findings"]:
            raise ValueError("invalid diagnostic inventory header")
        for entry in reader:
            name = entry["case"]
            ids = (entry["findings"] or "").split()
            if (
                None in entry
                or not name
                or name in frozen
                or not ids
                or ids != [r["id"] for r in rows if belongs(r, name)]
            ):
                raise ValueError("diagnostic mapping changed")
            frozen[name] = ids
    if len(frozen) != 52 or {k for ids in frozen.values() for k in ids} != {
        row["id"] for row in rows
    }:
        raise ValueError("incomplete diagnostic inventory")
    return frozen


def diagnostic_report(path):
    return summarize(inventory(), cases(path))


def summarize(plan, results):
    if results.keys() != plan.keys():
        raise ValueError("diagnostic inventory changed")
    findings = {}
    for name, issues in plan.items():
        for issue in issues:
            summary = findings.setdefault(issue, dict(cases=[], passed=0, failed=[]))
            summary["cases"].append(name)
            if results[name]:
                summary["failed"].append(name)
            else:
                summary["passed"] += 1
    failed = sum(bool(message) for message in results.values())
    return dict(
        gate="blocked",  # Test results never grant independent sign-off.
        inventory_sha256=digest(INVENTORY),
        probes_sha256=digest(INVENTORY.with_name("probes.py")),
        counts=dict(passed=len(results) - failed, failed=failed),
        findings=dict(sorted(findings.items())),
    )


def build(run):
    rows = load()
    roster = run / "roster.csv"
    if roster.exists():
        assign(rows, roster)
    else:
        with (run / "roster-template.csv").open(
            "w", encoding="utf-8-sig", newline=""
        ) as f:
            writer = csv.writer(f)
            writer.writerow(["id", "assignee", "backup", "reviewer"])
            writer.writerows([r["id"], "", "", ""] for r in rows)
    base, current = [cases(run / (n + "-probes.xml")) for n in ("base", "current")]
    if base.keys() != current.keys() or current.keys() != inventory().keys():
        raise ValueError("diagnostic inventory changed")
    protected = list(ET.parse(run / "protection.xml").iter("testcase"))
    if not protected or any(len(n) for n in protected):
        raise ValueError("incomplete protection suite")
    mapped = set()
    for row in rows:
        ids = [n for n in current if belongs(row, n)]
        if not ids:
            raise ValueError(row["id"])
        mapped.update(ids)
        existing = [
            n.get("name")
            for n in protected
            if n.get("classname").split(".")[-1] == Path(row["existing"]).stem
        ]
        if not existing:
            raise ValueError(row["existing"])
        failures = [n for n in ids if current[n]]
        row.update(
            existing_cases=" ".join(existing),
            diagnostics=" ".join(ids) or "待端到端夹具",
            baseline_failed=" ".join(n for n in ids if base[n]),
            current_failed=" ".join(failures),
            status="已复现，待修复"
            if failures
            else "本例通过，待扩展"
            if ids
            else "已有相关回归，待端到端夹具",
            evidence="protection.xml"
            + (" base-probes.xml current-probes.xml failures.json" if ids else ""),
            blocker=row["followup"],
        )
    if mapped != set(base):
        raise ValueError("unregistered case")
    with (run / "issue-matrix.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    def save(name, value):
        (run / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    save(
        "failures.json",
        {
            n: dict(
                base=base[n] or "passed",
                current=current[n] or "passed",
                issues=[r["id"] for r in rows if belongs(r, n)],
            )
            for n in base
        },
    )
    save(
        "environment.json",
        dict(
            python=sys.version,
            executable=sys.executable,
            sqlite=sqlite3.sqlite_version,
            os=platform.platform(),
            machine=platform.machine(),
            timezone="UTC",
            market="Asia/Shanghai",
            dependencies="freeze.log",
            profile="validation",
        ),
    )

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT).decode().strip()

    sources = {
        INVENTORY,
        ROOT / "docs/RESEARCH_TRACK_SUCCESS_CRITERIA.md",
        PLAN,
        REVIEW,
        *Path(__file__).parent.glob("*.py"),
        Path(__file__).with_name("baseline.sh"),
        *ROOT.glob("requirements/constraints/*.txt"),
    }
    sources.update(ROOT / r[k] for r in rows for k in ("existing", "code"))
    sources.update(
        ROOT / p
        for p in git(
            "ls-files", "-m", "-o", "--exclude-standard", "--", "packages"
        ).splitlines()
        if (ROOT / p).is_file()
    )
    save("inputs.json", {str(p.relative_to(ROOT)): digest(p) for p in sorted(sources)})
    summary = []
    for name in (
        "base-strategy-factory",
        "base-akshare-mcp",
        "base-aiask-quant-core",
        "base-tests",
        "strategy-factory",
        "akshare-mcp",
        "aiask-quant-core",
        "offline",
        "protection",
        "base-probes",
        "current-probes",
    ):
        summary.append(
            name
            + " "
            + (run / (name + ".log")).read_text().strip().splitlines()[-1].strip("= ")
        )
    summary.append(
        "诊断覆盖 %d 项问题，另 %d 项仅有相关回归，需端到端夹具。详见 issue-matrix.csv。"
        % (
            sum(bool(r["probe"] != "-") for r in rows),
            sum(r["probe"] == "-" for r in rows),
        )
    )
    (run / "test-summary.txt").write_text("\n".join(summary) + "\n")
    (run / "diff-classification.md").write_text(
        "# 诊断状态变化\n\n"
        + "\n".join(
            f"- {n} 由 {'失败' if base[n] else '通过'} 变为 {'失败' if current[n] else '通过'}"
            for n in current
            if bool(base[n]) != bool(current[n])
        )
        + "\n\n其余用例通过或失败状态未变。具体断言见 failures.json。\n"
    )
    (run / "reviewer-signoff.md").write_text("""# 阶段 0 复核单

正式结论为 blocked。工程记录完成不代表业务准入。人员分配见 issue-matrix.csv，未指派时须由项目经理补齐。独立复核人待签。复核时检查原始提交导入路径、输入摘要、全部失败断言和未覆盖场景。禁止据此启动生产、迁移或调整门槛。

- P0-01 见 commit.txt、imports.log、inputs.json、environment.json、freeze.log。当前输入包含未提交的第一阶段改动。
- P0-02 见 issue-matrix.csv。existing_cases 只代表同一文件内执行过的相关测试，未据此关单。
- P0-03 见 failures.json 和双版本 probes 日志。保留 pytest 的失败退出码。D07 仅为行级敏感性，O17 仅检查有单一信号的任务。合成正对照不代表真实证书。
- P0-04 见 offline.log。合成日历仅供测试，禁止代替官方数据。
- P0-05 见 commands.txt、test-summary.txt 和 manifest.json。schema、生产对象谱系及生产回滚演练不适用，本阶段无业务写入或迁移。临时库测试结束即关闭，基线导出目录由脚本退出时清理。
""")
    save(
        "manifest.json",
        dict(
            phase="P0",
            applicability=declarations(),
            owner="测试及各工厂负责人",
            gate="blocked",
            roster_supplied=roster.exists(),
            commit=(run / "commit.txt").read_text().strip(),
            head=git("rev-parse", "HEAD"),
            start=(run / "start.txt").read_text().strip(),
            end=(run / "end.txt").read_text().strip(),
            files={
                p.name: digest(p)
                for p in sorted(run.iterdir())
                if p.is_file() and p.name != "manifest.json"
            },
        ),
    )
    print("\n".join(summary))
    return int(any(current.values()))


if __name__ == "__main__":
    sys.exit(build(Path(sys.argv[1])))
