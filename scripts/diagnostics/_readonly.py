"""Read-only SQLite access for directly executed repository diagnostics."""
from pathlib import Path
import sys

_SOURCE = Path(__file__).resolve().parents[2] / "packages/aiask-quant-core/src"
if _SOURCE.is_dir() and str(_SOURCE) not in sys.path:
    sys.path.insert(0, str(_SOURCE))

from aiask_quant_core.maintenance import open_readonly  # noqa: E402

__all__ = ["open_readonly"]
