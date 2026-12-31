"""Core repository composition. Repositories never open, commit or close the database."""

from .artifacts import ArtifactMixin
from .factor_storage import FactorStorageMixin
from .financials import FinancialsMixin
from .kline import KlineMixin
from .market_context import MarketContextMixin
from .market_flows import MarketFlowsMixin
from .market_temperature import MarketTemperatureStorageMixin
from .quotes import QuotesMixin
from .repository import SQLiteRepository
from .stock_info import StockInfoMixin
from .tdx_storage import TdxStorageMixin
from .value_codecs import SQLiteValueCodecs
from .vector_unified import VectorUnifiedMixin


class VectorRepository(VectorUnifiedMixin, SQLiteValueCodecs, SQLiteRepository):
    def __init__(self, driver):
        super().__init__(driver)
        self.get_vector_backend = driver.get_vector_backend
        self.supports_sqlite_python = driver.supports_sqlite_python


class MarketStorage(
    KlineMixin,
    StockInfoMixin,
    FinancialsMixin,
    QuotesMixin,
    MarketContextMixin,
    MarketTemperatureStorageMixin,
    MarketFlowsMixin,
    ArtifactMixin,
    FactorStorageMixin,
    TdxStorageMixin,
    SQLiteValueCodecs,
    SQLiteRepository,
):
    def __init__(self, driver):
        super().__init__(driver)
        self.vector = driver.vector
        self.get_vector_backend = driver.get_vector_backend


class MarketReadRepository:
    """Market provider without the write or factory operations of the aggregate."""

    def __init__(self, storage: MarketStorage):
        self.acquire = storage.acquire
        self.stock_code_column = storage._stocks_code_column
        self.count_factor_ic_history = storage.count_factor_ic_history
        self.count_market_events_normalized = storage.count_market_events_normalized
        self.get_market_event_evidence = storage.get_market_event_evidence
        self.count_stock_universe = storage.count_stock_universe
        self.get_factor_ic_history = storage.get_factor_ic_history
        self.get_factor_values = storage.get_factor_values
        self.get_financial_as_of = storage.get_financial_as_of
        self.get_financials = storage.get_financials
        self.get_index_klines = storage.get_index_klines
        self.get_klines = storage.get_klines
        self.get_latest_quote = storage.get_latest_quote
        self.get_latest_tdx_stock_extra = storage.get_latest_tdx_stock_extra
        self.get_limit_up_stats = storage.get_limit_up_stats
        self.get_margin_detail_latest = storage.get_margin_detail_latest
        self.get_margin_market_history = storage.get_margin_market_history
        self.get_margin_ranking = storage.get_margin_ranking
        self.get_market_temperature_snapshot_cache = storage.get_market_temperature_snapshot_cache
        self.get_north_fund_history = storage.get_north_fund_history
        self.get_recent_margin_summary = storage.get_recent_margin_summary
        self.get_recent_north_fund_summary = storage.get_recent_north_fund_summary
        self.get_sector_rotation_summary = storage.get_sector_rotation_summary
        self.get_stats = storage.get_stats
        self.get_stock_info = storage.get_stock_info
        self.get_stock_radar_run = storage.get_stock_radar_run
        self.get_tdx_consensus = storage.get_tdx_consensus
        self.get_tdx_data_completeness = storage.get_tdx_data_completeness
        self.get_tdx_kzz = storage.get_tdx_kzz
        self.get_tdx_relation = storage.get_tdx_relation
        self.get_tdx_stock_extra = storage.get_tdx_stock_extra
        self.list_intraday_bars = storage.list_intraday_bars
        self.list_market_events_normalized = storage.list_market_events_normalized
        self.list_market_headline_labels = storage.list_market_headline_labels
        self.list_market_temperature_snapshot_cache = storage.list_market_temperature_snapshot_cache
        self.list_stock_radar_candidates = storage.list_stock_radar_candidates
        self.list_stock_radar_push_logs = storage.list_stock_radar_push_logs
        self.list_stock_radar_runs = storage.list_stock_radar_runs
        self.list_stock_universe = storage.list_stock_universe
        self.list_stocks_by_codes = storage.list_stocks_by_codes
        self.search_stocks = storage.search_stocks
        self.summarize_stock_radar = storage.summarize_stock_radar


# Legacy aggregate exports are intentionally enumerated. Adding a helper
# to an implementation does not make it part of the adapter API.
MARKET_METHODS = frozenset({
    "_build_market_doc_uid", "_decode_json_field", "_financials_code_column",
    "_get_margin_detail_suffix_coverage", "_get_market_data_quality_gate", "_stocks_code_column",
    "count_factor_ic_history", "count_market_events_normalized", "count_stock_universe",
    "get_artifact_by_id", "get_factor_ic_history", "get_factor_values", "get_financial_as_of", "get_financials",
    "get_index_klines", "get_klines", "get_latest_quote", "get_latest_tdx_stock_extra",
    "get_market_event_evidence",
    "get_limit_up_stats", "get_margin_detail_latest", "get_margin_market_history",
    "get_margin_ranking", "get_market_temperature_snapshot_cache", "get_north_fund_history",
    "get_recent_margin_summary", "get_recent_north_fund_summary", "get_sector_rotation_summary",
    "get_stats", "get_stock_info", "get_stock_radar_run", "get_tdx_consensus",
    "get_tdx_data_completeness", "get_tdx_kzz", "get_tdx_relation", "get_tdx_stock_extra",
    "list_artifacts_db", "list_intraday_bars", "list_market_events_normalized",
    "list_market_headline_labels", "list_market_temperature_snapshot_cache",
    "list_stock_radar_candidates", "list_stock_radar_push_logs", "list_stock_radar_runs",
    "list_stock_universe", "list_stocks_by_codes", "merge_market_document_metadata",
    "save_artifact", "save_factor_ic", "save_factor_values", "save_factor_values_batch",
    "save_intraday_bars", "save_klines", "save_market_documents", "save_market_headline_labels",
    "save_market_temperature_snapshot", "save_quote", "save_research_reports",
    "save_stock_fund_flow", "save_stock_radar_push_log", "save_tdx_bkjy_daily",
    "save_tdx_consensus", "save_tdx_data_completeness", "save_tdx_financial",
    "save_tdx_gpjy_daily", "save_tdx_kzz", "save_tdx_relation", "save_tdx_scjy_daily",
    "save_tdx_stock_extra", "save_vector_documents", "search_stocks", "summarize_stock_radar",
    "upsert_market_event_normalized", "upsert_stock_radar_candidate", "upsert_stock_radar_run",
})

VECTOR_METHODS = frozenset({
    "_kline_pattern_profile_type", "cleanup_vector_collection_history",
    "ensure_vector_index_item_sqlite_python_index", "ensure_vector_profile_sqlite_python_index",
    "get_vector_collection", "get_vector_dimension_contract", "list_kline_pattern_windows",
    "list_vector_collections", "list_vector_dimension_contracts", "list_vector_hnsw_indexes",
    "list_vector_index_items", "list_vector_index_snapshots", "list_vector_profiles",
    "replace_vector_index_items", "save_kline_pattern_window", "save_vector_collection",
    "save_vector_index_snapshot", "save_vector_profile", "search_kline_pattern_windows",
    "search_market_doc_chunks", "search_vector_collection",
    "search_vector_index_items_by_embedding", "search_vector_profiles_by_embedding",
})

PAPER_LEDGER_METHODS = frozenset({
    "get_paper_account", "get_paper_account_by_strategy", "get_paper_nav_rows",
    "get_paper_order_summary", "list_paper_positions", "list_strategy_paper_orders",
    "list_strategy_paper_trades", "save_paper_account", "save_paper_nav", "save_paper_order",
    "save_paper_position", "save_paper_trade", "update_paper_account_status",
    "update_paper_order", "update_paper_trade_linkage",
})
