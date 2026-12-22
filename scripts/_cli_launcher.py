"""Select this source tree for a legacy script and its module subprocesses."""

from __future__ import annotations

import os
from pathlib import Path
import sys

if __package__:
    from ._integration_paths import aiask_root, inject_source_paths, resolve_python_interpreter
else:
    from _integration_paths import aiask_root, inject_source_paths, resolve_python_interpreter


def prepare_source() -> None:
    root = aiask_root()
    os.environ.setdefault("AIASK_PROJECT_ROOT", str(root))
    inject_source_paths(root)

    # Respect an explicit deployment interpreter. Running a source command
    # with the user's current Python otherwise requires no environment lookup.
    if os.getenv("AIASK_FACTORY_PYTHON"):
        python = Path(os.environ["AIASK_FACTORY_PYTHON"]).expanduser()
    elif os.getenv("AIASK_VENV_PYTHON"):
        python, _ = resolve_python_interpreter()
    else:
        return
    if os.path.abspath(python) != os.path.abspath(sys.executable):
        try:
            os.execv(python, [str(python), str(Path(sys.argv[0]).resolve()), *sys.argv[1:]])
        except OSError as exc:
            raise SystemExit(f"AIASK interpreter unavailable: {python}: {exc}") from exc
