"""Offline checks for the project-wide distribution and CI profiles."""
from __future__ import annotations

import hashlib
import runpy
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[3]
TOOL = ROOT / "scripts/dependencies/profiles.py"
LOCKS = ROOT / "requirements/constraints"
TARGETS = {
    "aarch64-apple-darwin-3.13",
    "x86_64-manylinux_2_35-3.12",
    "x86_64-manylinux_2_35-3.13",
}


def _entries(path):
    return [line for line in path.read_text().splitlines() if line and not line.startswith("#")]


def _manifest(folder):
    return tomllib.loads((ROOT / "packages" / folder / "pyproject.toml").read_text())


def test_all_manifest_local_dependencies_are_explicit_and_resolve_to_siblings():
    names = {p.parent.name: tomllib.loads(p.read_text())["project"]["name"] for p in ROOT.glob("packages/*/pyproject.toml")}
    assert len(names) == 8
    for folder in names:
        config = _manifest(folder)
        local = {Requirement(r).name for r in config["project"]["dependencies"]} & set(names.values())
        sources = config.get("tool", {}).get("uv", {}).get("sources", {})
        assert set(sources) == local, folder
        for name in local:
            source = sources[name]
            assert source["editable"] is True
            assert source["path"] == "../" + next(d for d, n in names.items() if n == name)


@pytest.mark.parametrize("folder", ["agent", "strategy-factory", "akshare-mcp"])
def test_checkout_and_storage_consumers_exclude_incompatible_quant_core(folder):
    requirements = map(Requirement, _manifest(folder)["project"]["dependencies"])
    quant = next(req for req in requirements if canonicalize_name(req.name) == "aiask-quant-core")
    assert not quant.specifier.contains("0.1.1")
    assert quant.specifier.contains(_manifest("aiask-quant-core")["project"]["version"])


def test_default_graph_and_optional_legacy_policy():
    provider = _manifest("akshare-mcp")["project"]
    finance = _manifest("finance-mcp-servers")["project"]
    optional = provider["optional-dependencies"]
    assert "efinance==0.5.8" in optional["legacy"]
    assert "efinance==0.5.8" in finance["dependencies"]
    assert "baostock==0.8.9" in optional["legacy"]
    assert "efinance" not in {Requirement(dep).name for dep in provider["dependencies"]}
    standard = {canonicalize_name(Requirement(r).name) for r in _entries(ROOT / "requirements/standard.in")}
    assert {"mcp", "ta-lib", "efinance", "requests", "httpx"} <= standard
    assert not standard & {"pytest", "hatchling", "baostock", "ray", "playwright", "mlflow"}
    assert {"pytest", "pytest-asyncio"} <= {Requirement(r).name for r in _entries(ROOT / "requirements/test.in")}
    assert {"build", "hatchling", "setuptools", "wheel"} <= {
        Requirement(r).name for r in _entries(ROOT / "requirements/build.in")
    }
    locals_ = _entries(ROOT / "requirements/local.txt")
    order = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hermes-aiask"]["package_order"]
    assert locals_ == ["./" + directory for directory in order]


def test_all_target_constraints_and_canonical_entry_point_verify_from_other_cwd(tmp_path):
    assert {p.stem for p in LOCKS.glob("*.txt")} == TARGETS
    for target in TARGETS:
        rows = _entries(LOCKS / (target + ".txt"))
        pins = dict(r.split("==") for r in rows)
        assert len(pins) == len(rows)
        assert pins["mcp"].startswith("2.")
        assert pins["httpx"] == "0.28.1"
        assert not set(pins) & {"akshare-mcp", "aiask-quant-core", "strategy-factory"}
    subprocess.run([sys.executable, "-B", TOOL, "check"], cwd=tmp_path, check=True)


def test_checker_detects_profile_and_transitive_drift_and_refuses_unknown_targets(tmp_path):
    tool = runpy.run_path(str(TOOL))
    _copy_manifests(tmp_path)
    tool["check"](tmp_path)
    f = tmp_path / "requirements/test.in"
    f.write_text(f.read_text() + "pytest==0.1\n")
    with pytest.raises(ValueError, match="test.in"):
        tool["check"](tmp_path)
    tool["export"](tmp_path)
    tool["check"](tmp_path)
    f = tmp_path / "requirements/constraints/x86_64-manylinux_2_35-3.12.txt"
    f.write_text("".join(line for line in f.read_text().splitlines(keepends=True) if not line.startswith("httpcore==")))
    with pytest.raises(ValueError, match="3.12"):
        tool["check"](tmp_path)
    with pytest.raises(ValueError, match="unsupported"):
        tool["target_name"]("Darwin", "arm64", "3.12")


def test_historical_locks_match_their_archived_checksums():
    old = ROOT / "docs/archive/dependencies/packages-20261222.sha256"
    rows = [line.split("  ") for line in old.read_text().splitlines()]
    assert len(rows) == 7
    for expected, path in rows:
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == expected
    assert not list(ROOT.glob("packages/*/uv.lock"))
    assert not (ROOT / "packages/akshare-mcp/requirements.lock.txt").exists()


def _copy_manifests(tmp_path):
    for pattern in ["pyproject.toml", "packages/*/pyproject.toml", "requirements/*.in", "requirements/*.txt",
                    "requirements/constraints/*.txt", "packages/akshare-mcp/requirements.txt",
                    "packages/*/src/*/__init__.py"]:
        for source in ROOT.glob(pattern):
            dest = tmp_path / source.relative_to(ROOT)
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(source, dest)


@pytest.mark.parametrize(("package", "module", "attr"), [
    ("akshare-mcp", "akshare_mcp", "__version__"),
    ("finance-mcp-servers", "aiask_finance_mcp", "__version__"),
    ("aiask-skills", "aiask_skills", "VERSION"),
])
def test_declared_distribution_versions_match_runtime_exports(tmp_path, package, module, attr):
    _copy_manifests(tmp_path)
    check = runpy.run_path(str(TOOL))["check"]
    check(tmp_path)
    init = tmp_path / "packages" / package / "src" / module / "__init__.py"
    init.write_text(f'{attr} = "0.0.0"\n')
    with pytest.raises(ValueError, match="package version mismatch"):
        check(tmp_path)


@pytest.mark.parametrize("upgrade", [False, True])
def test_resolution_uses_each_target_and_private_cache(tmp_path, monkeypatch, upgrade):
    _copy_manifests(tmp_path)
    tool = runpy.run_path(str(TOOL))
    seen = []
    monkeypatch.setenv("UV_INDEX_URL", "https://example.invalid")

    def compile_target(command, *, cwd, env, **kwargs):
        assert command[0] == "uv" and "compile" in command and "run" not in command
        assert "UV_INDEX_URL" not in env
        assert cwd == tmp_path
        assert env["UV_PYTHON_DOWNLOADS"] == "never"
        for name in ("HOME", "UV_CACHE_DIR", "XDG_CACHE_HOME", "TMPDIR"):
            assert Path(env[name]).resolve().is_relative_to(tmp_path.resolve())
        platform = command[command.index("--python-platform") + 1]
        python = command[command.index("--python-version") + 1]
        target = f"{platform}-{python}"
        if platform == "aarch64-apple-darwin":
            assert env["MACOSX_DEPLOYMENT_TARGET"] == "14.0"
        else:
            assert "MACOSX_DEPLOYMENT_TARGET" not in env
        seen.append(target)
        if upgrade:
            assert "--constraints" not in command
        else:
            assert Path(command[command.index("--constraints") + 1]).stem == target
        return subprocess.CompletedProcess(command, 0, "\n".join(_entries(LOCKS / f"{target}.txt")))

    monkeypatch.setattr(subprocess, "run", compile_target)
    tool["resolve"](tmp_path, upgrade=upgrade)
    assert len(seen) == 3 and set(seen) == TARGETS
    tool["check"](tmp_path)


def test_failed_target_does_not_replace_successful_target_pins(tmp_path, monkeypatch):
    _copy_manifests(tmp_path)
    tool = runpy.run_path(str(TOOL))
    locks = tmp_path / "requirements/constraints"
    before = {p: p.read_bytes() for p in locks.glob("*.txt")}

    def compile_target(command, **kwargs):
        platform = command[command.index("--python-platform") + 1]
        if platform.startswith("aarch64-"):
            text = (LOCKS / "aarch64-apple-darwin-3.13.txt").read_text()
            return subprocess.CompletedProcess(command, 0, text.replace("httpcore==1.0.9", "httpcore==1.0.8"))
        return subprocess.CompletedProcess(command, 1, "", "unresolvable")

    monkeypatch.setattr(subprocess, "run", compile_target)
    with pytest.raises(ValueError, match="x86_64"):
        tool["resolve"](tmp_path, upgrade=True)
    assert {p: p.read_bytes() for p in locks.glob("*.txt")} == before


def test_installed_check_does_not_confuse_resolved_pins_with_local_environment(monkeypatch):
    tool = runpy.run_path(str(TOOL))
    monkeypatch.setitem(tool["check"].__globals__, "_current_target", lambda: "aarch64-apple-darwin-3.13")
    versions = tool["pins"]((LOCKS / "aarch64-apple-darwin-3.13.txt").read_text())
    for path in ROOT.glob("packages/*/pyproject.toml"):
        project = tomllib.loads(path.read_text())["project"]
        versions[canonicalize_name(project["name"])] = project["version"]
    monkeypatch.setattr(tool["importlib"].metadata, "version", versions.__getitem__)
    tool["check"](ROOT, installed=True)
    versions["pytest"] = "0.9.9"
    with pytest.raises(ValueError, match="pytest"):
        tool["check"](ROOT, installed=True)

    versions["pytest"] = "9.0.2"
    versions["aiask-agent-reference"] = "0.1.0"
    with pytest.raises(ValueError, match="aiask-agent-reference"):
        tool["check"](ROOT, installed=True)


def test_target_detection_rejects_incompatible_linux_abis(monkeypatch):
    tool = runpy.run_path(str(TOOL))
    monkeypatch.setattr(tool["platform"], "system", lambda: "Linux")
    monkeypatch.setattr(tool["platform"], "machine", lambda: "x86_64")
    for result in (("musl", "1.2"), ("glibc", "2.31"), ("", "")):
        monkeypatch.setattr(tool["platform"], "libc_ver", lambda: result)
        with pytest.raises(ValueError, match="glibc"):
            tool["_current_target"]()
    monkeypatch.setattr(tool["platform"], "libc_ver", lambda: ("glibc", "2.35"))
    assert tool["_current_target"]().startswith("x86_64-manylinux_2_35-")


@pytest.mark.parametrize(
    ("folder", "runtime", "test_tools"),
    [
        ("agent", {"mcp", "httpx", "httpx2", "uvicorn"}, {"pytest", "pytest-asyncio"}),
        ("akshare-mcp", {"mcp", "httpx", "starlette", "uvicorn"}, {"packaging", "pytest", "pytest-asyncio"}),
        ("strategy-factory", {"scipy"}, {"pytest", "pytest-asyncio"}),
        ("aiask-quant-core", {"scipy"}, {"pytest", "pytest-asyncio"}),
    ],
)
def test_individual_manifests_cover_runtime_and_async_tests(folder, runtime, test_tools):
    """The combined environment can hide a missing dependency in one package."""
    project = _manifest(folder)["project"]
    targets = {
        target: dict(line.split("==") for line in _entries(LOCKS / f"{target}.txt"))
        for target in TARGETS
    }
    for profile, requirements, required in (
        ("standard", project["dependencies"], runtime),
        ("test", project["optional-dependencies"].get("test", []), test_tools),
    ):
        declared = {canonicalize_name(req.name): req for req in map(Requirement, requirements)}
        assert required <= declared.keys(), (folder, profile, required - declared.keys())
        exported = {Requirement(line) for line in _entries(ROOT / f"requirements/{profile}.in")}
        for name in required:
            req = declared[name]
            assert req in exported
            assert req.marker is None
            for target, locked in targets.items():
                assert req.specifier.contains(locked[name]), (target, req, locked[name])
    assert test_tools.isdisjoint(canonicalize_name(Requirement(raw).name) for raw in project["dependencies"])
