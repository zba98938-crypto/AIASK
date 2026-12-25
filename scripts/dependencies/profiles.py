"""Export the eight project manifests and verify target-specific third-party constraints.

Only the explicit resolve command uses a package index. The default checker runs offline.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.metadata
import os
import platform
import subprocess
import sys
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
TARGETS = (
    "aarch64-apple-darwin-3.13",
    "x86_64-manylinux_2_35-3.12",
    "x86_64-manylinux_2_35-3.13",
)
INPUTS = tuple(Path(f"requirements/{profile}.in") for profile in ("standard", "build", "test"))
HEADER = "# Generated from pyproject.toml by scripts/dependencies/profiles.py. Do not edit.\n"
LOCKS = Path("requirements/constraints")


def target_name(system: str, machine: str, python: str) -> str:
    triples = {("Darwin", "arm64"): "aarch64-apple-darwin", ("Linux", "x86_64"): "x86_64-manylinux_2_35"}
    target = f"{triples.get((system, machine))}-{python}"
    if target not in TARGETS:
        raise ValueError(f"unsupported target {system} {machine} Python {python}")
    return target


def _current_target() -> str:
    current = target_name(platform.system(), platform.machine(), f"{sys.version_info.major}.{sys.version_info.minor}")
    if platform.python_implementation() != "CPython":
        raise ValueError("the published profiles require CPython")
    if current.startswith("aarch64-"):
        release = platform.mac_ver()[0]
        if not release or Version(release) < Version("14"):
            raise ValueError("macOS 14 or newer is required by the Apple Silicon profile")
    else:
        libc, release = platform.libc_ver()
        if libc != "glibc" or not release or Version(release) < Version("2.35"):
            raise ValueError("glibc 2.35 or newer is required by the Linux profile")
    return current


def _render(lines) -> str:
    return HEADER + "".join(f"{line}\n" for line in lines)


# The HTTP and MCP protocol versions are independent of wheel releases.
VERSION_EXPORTS = {
    "akshare-mcp": ("akshare_mcp", "__version__"),
    "finance-mcp-servers": ("aiask_finance_mcp", "__version__"),
    "aiask-skills": ("aiask_skills", "VERSION"),
}


def _check_version(directory: Path, expected: str) -> None:
    exported = VERSION_EXPORTS.get(directory.name)
    if exported is None:
        return
    module, attribute = exported
    init = directory / "src" / module / "__init__.py"
    versions = [
        ast.literal_eval(node.value)
        for node in ast.parse(init.read_bytes(), filename=str(init)).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == attribute for target in node.targets)
    ]
    if versions != [expected]:
        raise ValueError(f"package version mismatch in {init}")


def profiles(root: Path) -> dict[Path, str]:
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    order = [Path(p) for p in config["tool"]["hermes-aiask"]["package_order"]]
    discovered = {p.parent.relative_to(root) for p in root.glob("packages/*/pyproject.toml")}
    if len(order) != len(discovered) or set(order) != discovered:
        raise ValueError("package_order must contain every package exactly once")
    manifests = {p: tomllib.loads((root / p / "pyproject.toml").read_text(encoding="utf-8")) for p in order}
    local = {canonicalize_name(m["project"]["name"]): p for p, m in manifests.items()}
    if len(local) != len(order):
        raise ValueError("duplicate distribution name among local packages")

    external = set()
    build = set(config["dependency-groups"]["build"])
    tests = set()
    exports = {}
    for directory, manifest in manifests.items():
        project = manifest["project"]
        sources = manifest.get("tool", {}).get("uv", {}).get("sources", {})
        siblings = set()
        direct = []
        for raw in project["dependencies"]:
            req = Requirement(raw)
            name = canonicalize_name(req.name)
            if name not in local:
                external.add(raw)
                direct.append(raw)
                continue
            siblings.add(name)
            sibling = local[name]
            relative = "../" + sibling.name
            if sources.get(name) != {"path": relative, "editable": True} or order.index(sibling) >= order.index(directory):
                raise ValueError(f"{directory} requires an earlier sibling source for {name}")
            if not req.specifier.contains(manifests[sibling]["project"]["version"]):
                raise ValueError(f"{directory} requires an incompatible local {req}")
            direct.append(f"-e {relative}")
        if set(sources) != siblings:
            raise ValueError(f"unexpected sibling sources in {directory}")
        for target in TARGETS:
            if not SpecifierSet(project["requires-python"]).contains(target.rsplit("-", 1)[1]):
                raise ValueError(f"unsupported {target} in {directory}")
        build.update(manifest["build-system"]["requires"])
        extras = project.get("optional-dependencies", {})
        tests.update(extras.get("test", extras.get("dev", [])))
        if directory.name == "akshare-mcp":
            exports[directory / "requirements.txt"] = _render(direct)
        _check_version(root / directory, project["version"])

    for path, entries in zip(INPUTS, (external, build, tests), strict=True):
        exports[path] = _render(sorted(entries, key=str.casefold))
    exports[Path("requirements/local.txt")] = _render(f"./{p.as_posix()}" for p in order)
    return exports


def _output(root: Path, relative: Path) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"dependency output outside the project: {relative}")
    return path


def export(root: Path) -> None:
    outputs = [(_output(root, path), content) for path, content in profiles(root).items()]
    for path, content in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line and not line.startswith("#")]


def pins(text: str) -> dict[str, str]:
    versions = {}
    for line in _lines(text):
        name, _, version = line.partition("==")
        if name in versions or name != canonicalize_name(name, validate=True) or not version:
            raise ValueError(f"expected one exact normalized pin per distribution, got {line!r}")
        Version(version)
        versions[name] = version
    return versions


def constraints(target: str, text: str, inputs: dict[Path, str]) -> str:
    versions = pins(text)
    for path in INPUTS:
        for raw in _lines(inputs[path]):
            req = Requirement(raw)
            version = versions.get(canonicalize_name(req.name))
            if version is None or not req.specifier.contains(version):
                raise ValueError(f"{target} does not satisfy {req} from {path}")
    lines = "".join(f"{name}=={versions[name]}\n" for name in sorted(versions))
    snapshot = target + "\n" + "".join(inputs[p] for p in INPUTS) + lines
    digest = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
    return f"{HEADER}# Target {target}\n# Profiles and pins SHA256 {digest}\n{lines}"


def check(root: Path, *, installed: bool = False) -> None:
    inputs = profiles(root)
    for path, content in inputs.items():
        if (root / path).read_text(encoding="utf-8") != content:
            raise ValueError(f"outdated export {path}. Run profiles.py export")
    for target in TARGETS:
        path = root / LOCKS / f"{target}.txt"
        actual = path.read_text(encoding="utf-8")
        if actual != constraints(target, actual, inputs):
            raise ValueError(f"stale constraints for {target}. Run profiles.py resolve")
    if installed:
        text = (root / LOCKS / f"{_current_target()}.txt").read_text(encoding="utf-8")
        expected_versions = pins(text)
        for path in root.glob("packages/*/pyproject.toml"):
            project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
            expected_versions[canonicalize_name(project["name"])] = project["version"]
        for name, expected in expected_versions.items():
            actual = importlib.metadata.version(name)
            if Version(actual) != Version(expected):
                raise ValueError(f"{name} requires {expected}, installed {actual}")


def _resolver_environment(root: Path) -> dict[str, str]:
    # Resolve in a private cache without inheriting an install target, index or credentials.
    work = root / ".aiask-local"
    home, cache, temp = work / "home", work / "cache", work / "tmp"
    for directory in (home, cache, temp, cache / "uv"):
        if not directory.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"dependency working directory outside the project: {directory}")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return {
        "PATH": os.environ["PATH"], "HOME": str(home),
        "XDG_CACHE_HOME": str(cache), "UV_CACHE_DIR": str(cache / "uv"),
        "TMP": str(temp), "TEMP": str(temp), "TMPDIR": str(temp),
        "PYTHONDONTWRITEBYTECODE": "1", "UV_PYTHON_DOWNLOADS": "never",
    }


def resolve(root: Path, *, upgrade: bool) -> None:
    """Replay every target, keeping the previous pins unless an upgrade is explicit."""
    inputs = profiles(root)
    for path in INPUTS:
        if (root / path).read_text(encoding="utf-8") != inputs[path]:
            raise ValueError(f"run profiles.py export before resolving {path}")
    results = {}
    destinations = {target: _output(root, LOCKS / f"{target}.txt") for target in TARGETS}
    env = _resolver_environment(root)
    for target in TARGETS:
        triple, python = target.rsplit("-", 1)
        destination = destinations[target]
        command = [
            "uv", "--no-config", "--no-python-downloads", "pip", "compile", *map(str, INPUTS),
            "--python", sys.executable, "--python-platform", triple, "--python-version", python,
            "--no-header", "--no-annotate", "--no-sources",
        ]
        if not upgrade:
            command.extend(["--constraints", str(destination)])
        # The arm64 TA-Lib 0.6.8 wheel targets macOS 14. The default cross-target
        # environment otherwise evaluates the older macOS 11 tags.
        target_env = {**env, "MACOSX_DEPLOYMENT_TARGET": "14.0"} if triple == "aarch64-apple-darwin" else env
        completed = subprocess.run(command, cwd=root, env=target_env, capture_output=True, text=True)
        if completed.returncode:
            raise ValueError(f"resolution failed for {target}\n{completed.stderr[-1800:]}")
        results[destination] = constraints(target, completed.stdout, inputs)
    if upgrade:
        for path, content in results.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    else:
        for path, content in results.items():
            if path.read_text(encoding="utf-8") != content:
                raise ValueError(f"locked resolution changed for {path}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "export", "target", "resolve"), default="check", nargs="?")
    parser.add_argument("--installed", action="store_true", help="check installed versions against this host's pins")
    parser.add_argument("--upgrade", action="store_true", help="generate new constraints for all targets")
    args = parser.parse_args(argv)
    if (args.upgrade and args.command != "resolve") or (args.installed and args.command != "check"):
        parser.error("--upgrade requires resolve and --installed requires check")
    try:
        if args.command == "target":
            print(LOCKS / f"{_current_target()}.txt")
            return 0
        if args.command == "export":
            export(ROOT)
        elif args.command == "resolve":
            resolve(ROOT, upgrade=args.upgrade)
        else:
            check(ROOT, installed=args.installed)
    except (OSError, ValueError, KeyError, importlib.metadata.PackageNotFoundError) as exc:
        print(f"dependency {args.command} failed: {exc}", file=sys.stderr)
        return 1
    print(f"dependency {args.command} passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
