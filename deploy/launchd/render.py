"""Render reviewable launchd plists without installing or loading an agent."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import plistlib
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from _integration_paths import project_path


def render(project: Path, python: Path, runtime: Path, output: Path) -> list[Path]:
    """Write fresh files. Never overwrite a prior render or create runtime dirs."""
    project = project_path(project.expanduser().resolve(), name="--project")
    base = project.parent.parent if project.parent.name == ".worktrees" and (project.parent.parent / ".git").is_dir() else project
    runtime, output = ((base / folder.expanduser()).resolve() for folder in (runtime, output))
    for name, folder in (("runtime", runtime), ("output", output)):
        if not folder.is_relative_to(base):
            raise ValueError(f"{name} must be inside the AIASK project")
    replacements = {
        "REPLACE_WITH_AIASK_ROOT": str(project),
        "REPLACE_WITH_AIASK_PYTHON": str(python.expanduser().absolute()),
        "REPLACE_WITH_RUNTIME_HOME": str(runtime),
    }

    def substitute(value):
        if isinstance(value, str):
            for marker, path in replacements.items():
                if value.startswith(marker):
                    return path + value[len(marker):]
        if isinstance(value, list):
            return [substitute(item) for item in value]
        if isinstance(value, dict):
            return {key: substitute(item) for key, item in value.items()}
        return value

    rendered = {}
    for source in sorted(Path(__file__).parent.glob("*.plist.template")):
        config = substitute(plistlib.loads(source.read_bytes()))
        for key in ("StandardOutPath", "StandardErrorPath"):
            if not Path(config[key]).resolve().is_relative_to(base):
                raise ValueError(f"{key} must be inside the AIASK project")
        command = config["ProgramArguments"]
        if command[2] == "-m":
            if command[3] != "strategy_factory.cli.supervisor":
                raise ValueError(f"Unknown launchd module: {command[3]}")
            entry = project / "packages/strategy-factory/src/strategy_factory/cli/supervisor.py"
            sources = sorted((project / "packages").glob("*/src"))
            config["EnvironmentVariables"].update({
                "PYTHONPATH": os.pathsep.join(str(path) for path in sources if path.is_dir()),
                "AIASK_PROJECT_ROOT": str(project),
            })
        else:
            entry = Path(command[2])
        if not entry.resolve().is_relative_to(project):
            raise ValueError("Entrypoint must belong to this checkout")
        for path in (command[0], entry):
            if not Path(path).is_file():
                raise FileNotFoundError(path)
        destination = output / source.name.removesuffix(".template")
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        rendered[destination] = plistlib.dumps(config, sort_keys=False)
    if not rendered:
        raise FileNotFoundError("No launchd templates found")
    output.mkdir(parents=True, exist_ok=True)
    for destination, data in rendered.items():
        with destination.open("xb") as stream:
            stream.write(data)
    return list(rendered)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("project", "python", "runtime", "output"):
        parser.add_argument(f"--{option}", required=True, type=Path)
    for rendered_path in render(**vars(parser.parse_args())):
        print(rendered_path)
