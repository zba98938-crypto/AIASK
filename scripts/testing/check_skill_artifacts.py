"""Build the finance bundle twice and verify metadata and bytes without a checkout."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "packages" / "aiask-skills"
CANONICAL = ROOT / "skills" / "finance"


def build(folder: Path, destination: Path, target: str) -> Path:
    destination.mkdir()
    subprocess.run(
        [sys.executable, "-B", "-m", "hatchling", "build", "-t", target, "-d", str(destination)],
        cwd=folder, check=True, timeout=120,
    )
    artifact, = destination.iterdir()
    return artifact


def discover(folder: Path, work: Path) -> list[dict]:
    # -I -S prevents an existing editable install or user site from masking a missing file.
    code = """
import json, sys
sys.path.insert(0, sys.argv[1])
import aiask_skills
records = aiask_skills.discover()
for record in records:
    del record['path']
print(json.dumps(records, sort_keys=True))
"""
    return json.loads(subprocess.check_output(
        [sys.executable, "-BIS", "-c", code, str(folder)], cwd=work, text=True, timeout=30,
    ))


def verify(folder: Path, expected: dict[str, str]) -> None:
    manifest = json.loads((folder / "manifest.sha256.json").read_bytes())
    actual = {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.rglob("*")
        if path.is_file() and path.parent != folder
    }
    if not expected or actual != expected or manifest != expected:
        raise RuntimeError(f"Inconsistent skill files or SHA-256 manifest in {folder}")


def main() -> None:
    expected = {
        path.relative_to(CANONICAL).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in CANONICAL.rglob("*")
        if path.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in path.relative_to(CANONICAL).parts)
    }
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _integration_paths import runtime_temp_dir

    with tempfile.TemporaryDirectory(prefix="aiask-bundle-check-", dir=runtime_temp_dir()) as tmp:
        work = Path(tmp)
        records = discover(PACKAGE / "src", work)
        wheel = build(PACKAGE, work / "direct", "wheel")
        sdist = build(PACKAGE, work / "source", "sdist")
        with tarfile.open(sdist) as archive:
            archive.extractall(work / "unpacked", filter="data")
        source, = (work / "unpacked").iterdir()
        verify(source / "src/aiask_skills/bundle", expected)
        rebuilt = build(source, work / "rebuilt", "wheel")
        for artifact in (wheel, rebuilt):
            installed = artifact.parent / "installed"
            with zipfile.ZipFile(artifact) as archive:
                if len(archive.namelist()) != len(set(archive.namelist())):
                    raise RuntimeError(f"Duplicate wheel entry in {artifact}")
                archive.extractall(installed)
            verify(installed / "aiask_skills/bundle", expected)
            if not records or records != discover(installed, work):
                raise RuntimeError(f"Installed discovery differs in {artifact}")
        # A damaged sdist must not silently bless different text on a rebuild.
        damaged = next((source / "src/aiask_skills/bundle").glob("*/SKILL.md"))
        damaged.write_bytes(b"modified after build")
        result = subprocess.run(
            [sys.executable, "-B", "-m", "hatchling", "build", "-t", "wheel", "-d", str(work / "damaged")],
            cwd=source, capture_output=True, text=True, timeout=120,
        )
        if not result.returncode or "skill_manifest_mismatch" not in result.stderr:
            raise RuntimeError(f"Wrong result for damaged sdist: {result.stderr}")
    print(f"Verified direct wheel, sdist, rebuilt wheel and drift rejection: {len(records)} skills, {len(expected)} files")


if __name__ == "__main__":
    main()
