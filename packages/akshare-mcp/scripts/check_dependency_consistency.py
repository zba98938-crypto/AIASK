"""Keep the package's original offline consistency check entry point."""
from pathlib import Path
from runpy import run_path


def main() -> int:
    tool = Path(__file__).resolve().parents[3] / "scripts/dependencies/profiles.py"
    return run_path(str(tool))["main"](["check"])


if __name__ == "__main__":
    raise SystemExit(main())
