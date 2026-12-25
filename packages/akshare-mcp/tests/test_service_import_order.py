"""Loading sync commands first cannot disable the host's embedding service."""
import os
import subprocess
import sys


def test_sync_package_does_not_break_host_storage_hooks(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-B", "-c", """
from akshare_mcp.services.market_data_sync import factor_context
from akshare_mcp.storage import get_db
from aiask_quant_core.storage.runtime_hooks import get_text_embedding_service_factory
from akshare_mcp.runtime import configure_local_strategy_factory_runtime
assert get_text_embedding_service_factory() is None
configure_local_strategy_factory_runtime()
assert callable(get_text_embedding_service_factory())
"""],
        env={**os.environ, "HOME": str(tmp_path), "AIASK_RUNTIME_HOME": str(tmp_path),
             "AIASK_LOAD_PROJECT_ENV": "0"}, cwd=tmp_path, capture_output=True,
        text=True, timeout=45,
    )
    assert proc.returncode == 0, proc.stderr
