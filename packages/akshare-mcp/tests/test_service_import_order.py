"""Loading sync commands first cannot disable the host's embedding service."""

import os
from pathlib import Path
import subprocess
import sys


def test_sync_package_does_not_break_host_storage_hooks(tmp_path):
    # The child changes directory and does not inherit pytest's pythonpath.
    packages = Path(__file__).resolve().parents[2]
    sources = [
        str(packages / name / "src")
        for name in ("akshare-mcp", "aiask-quant-core", "strategy-factory")
    ]
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
from akshare_mcp.services.market_data_sync import factor_context
from akshare_mcp.storage import get_db
from aiask_quant_core.storage.runtime_hooks import get_text_embedding_service_factory
assert callable(get_text_embedding_service_factory())
""",
        ],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(sources),
            "HOME": str(tmp_path),
            "AIASK_RUNTIME_HOME": str(tmp_path),
            "AIASK_LOAD_PROJECT_ENV": "0",
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert proc.returncode == 0, proc.stderr
