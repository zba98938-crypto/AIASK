"""Audit factor research context."""
import argparse

from ._audit import configure_logging


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Refresh factor research context (news / notice / research / fund flow)."
    )
    parser.add_argument("--codes", type=str, default="")
    parser.add_argument("--scope-sources", "--scope_sources", dest="scope_sources",
                        type=str, default="explicit,representative,active_pool,factory_targets")
    parser.add_argument("--active-pool-limit", "--active_pool_limit",
                        dest="active_pool_limit", type=int, default=12)
    parser.add_argument("--task-run-limit", "--task_run_limit",
                        dest="task_run_limit", type=int, default=50)
    parser.add_argument("--news-days", "--news_days", dest="news_days",
                        type=int, default=30)
    parser.add_argument("--notice-days", "--notice_days", dest="notice_days",
                        type=int, default=30)
    parser.add_argument("--item-limit", "--item_limit", dest="item_limit",
                        type=int, default=10)
    parser.add_argument("--full", action="store_true",
                        help="Disable warmup-mode caps and run a full ingest "
                             "with embedding + snapshot. Default is warmup-mode "
                             "to fit inside DATA_SYNC_FACTOR_CONTEXT_TIMEOUT_SEC=45s.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    from aiask_quant_core.storage import run_with_db_cleanup
    from ..services.market_data_sync import factor_context
    from ..runtime import configure_local_strategy_factory_runtime

    configure_local_strategy_factory_runtime()
    configure_logging()
    return run_with_db_cleanup(factor_context.run(factor_context.Options(**vars(args))))


if __name__ == "__main__":
    raise SystemExit(main())
