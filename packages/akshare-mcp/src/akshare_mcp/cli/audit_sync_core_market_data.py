"""Audit core market data."""
import argparse
from datetime import datetime

from ._audit import configure_logging


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audit / refresh core market data (indices, north fund flow, margin)."
    )
    parser.add_argument("--years", type=int, default=1)
    parser.add_argument("--stock-codes", "--stock_codes", dest="stock_codes",
                        type=str, default="")
    parser.add_argument("--calendar-year", "--calendar_year", dest="calendar_year",
                        type=int, default=datetime.now().year)
    parser.add_argument("--north-days", "--north_days", dest="north_days",
                        type=int, default=365)
    parser.add_argument("--margin-days", "--margin_days", dest="margin_days",
                        type=int, default=90)
    parser.add_argument("--full", action="store_true",
                        help="Disable warmup-mode caps and re-enable "
                             "ENABLE_EXTERNAL_GAP_FILL if set in the "
                             "environment. Default is warmup-mode (no external "
                             "gap fill) so the script fits inside "
                             "DATA_SYNC_CORE_MARKET_TIMEOUT_SEC=45s.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    from aiask_quant_core.storage import run_with_db_cleanup
    from ..services.market_data_sync import core_market
    from ..env_loader import load_mcp_env

    load_mcp_env(override=False)
    from ..runtime import configure_local_strategy_factory_runtime

    configure_local_strategy_factory_runtime()
    configure_logging()
    return run_with_db_cleanup(core_market.run(core_market.Options(**vars(args))))


if __name__ == "__main__":
    raise SystemExit(main())
