"""Forward signals, event snapshots, returns and trade predictions."""

from aiask_quant_core.storage.sqlite.schema_base import ensure_schema_object


async def init_signals(conn) -> None:
    # 28. 策略前向信号表
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_signals (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL,
            signal_date TEXT NOT NULL,
            code TEXT NOT NULL,
            signal SMALLINT NOT NULL,
            score REAL,
            execution_semantic_mode TEXT,
            action_source TEXT,
            event_action TEXT,
            action_reason TEXT,
            signal_metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, signal_date, code)
        );
        CREATE INDEX IF NOT EXISTS idx_strategy_signals_strategy
            ON strategy_signals(strategy_id, signal_date DESC);
        CREATE INDEX IF NOT EXISTS idx_strategy_signals_date
            ON strategy_signals(signal_date DESC);
    """)
    await conn.execute("""
        ALTER TABLE strategy_signals
        ADD COLUMN IF NOT EXISTS execution_semantic_mode TEXT;
    """)
    await conn.execute("""
        ALTER TABLE strategy_signals
        ADD COLUMN IF NOT EXISTS action_source TEXT;
    """)
    await conn.execute("""
        ALTER TABLE strategy_signals
        ADD COLUMN IF NOT EXISTS event_action TEXT;
    """)
    await conn.execute("""
        ALTER TABLE strategy_signals
        ADD COLUMN IF NOT EXISTS action_reason TEXT;
    """)
    await conn.execute("""
        ALTER TABLE strategy_signals
        ADD COLUMN IF NOT EXISTS signal_metadata TEXT DEFAULT '{}';
    """)
    # Market phase 7 precedes this schema owner on a new database. Create the
    # indexes here as well so the first bootstrap finishes the fresh schema.
    await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_strategy_signals_semantic_mode
            ON strategy_signals(execution_semantic_mode, signal_date DESC);
        CREATE INDEX IF NOT EXISTS idx_strategy_signals_action_source
            ON strategy_signals(action_source, signal_date DESC);
    """)
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_signal_event_snapshots (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL,
            code TEXT NOT NULL,
            as_of_date TEXT NOT NULL,
            latest_bar_date TEXT,
            latest_bar_signal SMALLINT NOT NULL DEFAULT 0,
            execution_semantic_mode TEXT,
            latest_event_index INTEGER,
            latest_event_date TEXT,
            latest_event_signal SMALLINT,
            latest_event_action TEXT,
            latest_event_action_source TEXT,
            latest_event_reason TEXT,
            latest_event_units REAL,
            latest_entry_date TEXT,
            latest_exit_date TEXT,
            event_count INTEGER NOT NULL DEFAULT 0,
            recent_events TEXT DEFAULT '[]',
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, code, as_of_date)
        );
        CREATE INDEX IF NOT EXISTS idx_strategy_signal_event_snapshots_lookup
            ON strategy_signal_event_snapshots(strategy_id, code, as_of_date DESC, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_strategy_signal_event_snapshots_strategy
            ON strategy_signal_event_snapshots(strategy_id, as_of_date DESC, updated_at DESC);
    """)
    await ensure_schema_object(conn, "VIEW", "strategy_signal_event_snapshots_latest", """
        CREATE VIEW IF NOT EXISTS strategy_signal_event_snapshots_latest AS
        SELECT
            id,
            strategy_id,
            code,
            as_of_date,
            latest_bar_date,
            latest_bar_signal,
            execution_semantic_mode,
            latest_event_index,
            latest_event_date,
            latest_event_signal,
            latest_event_action,
            latest_event_action_source,
            latest_event_reason,
            latest_event_units,
            latest_entry_date,
            latest_exit_date,
            event_count,
            recent_events,
            metadata,
            created_at,
            updated_at
        FROM (
            SELECT *,
                   ROW_NUMBER() OVER (
                       PARTITION BY strategy_id, code
                       ORDER BY as_of_date DESC, updated_at DESC, id DESC
                   ) AS rn
            FROM strategy_signal_event_snapshots
        )
        WHERE rn = 1;
    """)

    # 29. 前向收益验证表
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS signal_forward_returns (
            id INTEGER PRIMARY KEY,
            signal_id INTEGER NOT NULL,
            forward_days INTEGER NOT NULL,
            actual_return REAL,
            calculated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(signal_id, forward_days)
        );
        CREATE INDEX IF NOT EXISTS idx_signal_fwd_signal
            ON signal_forward_returns(signal_id);
    """)

    # 29.2 交易预测合同与结果表（P0: 只做冻结和持久化，不计算评分）
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_trade_predictions (
            prediction_id TEXT PRIMARY KEY,
            strategy_id TEXT NOT NULL,
            stock_code TEXT NOT NULL,
            prediction_as_of TEXT NOT NULL,
            target_trading_date TEXT NOT NULL,
            direction TEXT NOT NULL,
            confidence REAL,
            horizon TEXT,
            contract_version TEXT NOT NULL,
            contract_source TEXT DEFAULT 'explicit',
            contract_hash TEXT NOT NULL,
            contract_json TEXT DEFAULT '{}',
            prediction_status TEXT DEFAULT 'pending',
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_strategy_trade_predictions_strategy
            ON strategy_trade_predictions(strategy_id, target_trading_date DESC);
        CREATE INDEX IF NOT EXISTS idx_strategy_trade_predictions_stock_date
            ON strategy_trade_predictions(stock_code, target_trading_date DESC);
        CREATE INDEX IF NOT EXISTS idx_strategy_trade_predictions_status
            ON strategy_trade_predictions(prediction_status, target_trading_date DESC);

        CREATE TABLE IF NOT EXISTS strategy_trade_prediction_outcomes (
            outcome_id TEXT PRIMARY KEY,
            prediction_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            stock_code TEXT NOT NULL,
            actual_trading_date TEXT,
            score_version TEXT NOT NULL,
            score_status TEXT DEFAULT 'pending',
            trade_prediction_score REAL,
            outcome_json TEXT DEFAULT '{}',
            data_quality_status TEXT DEFAULT 'unknown',
            metadata TEXT DEFAULT '{}',
            calculated_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_strategy_trade_prediction_outcomes_prediction
            ON strategy_trade_prediction_outcomes(prediction_id, score_version);
        CREATE INDEX IF NOT EXISTS idx_strategy_trade_prediction_outcomes_strategy
            ON strategy_trade_prediction_outcomes(strategy_id, actual_trading_date DESC);
        CREATE INDEX IF NOT EXISTS idx_strategy_trade_prediction_outcomes_score
            ON strategy_trade_prediction_outcomes(score_status, trade_prediction_score DESC);

        ALTER TABLE strategy_trade_prediction_outcomes ADD COLUMN IF NOT EXISTS horizon_score_version TEXT;
        ALTER TABLE strategy_trade_prediction_outcomes ADD COLUMN IF NOT EXISTS retry_attempts INTEGER DEFAULT 0;
        ALTER TABLE strategy_trade_prediction_outcomes ADD COLUMN IF NOT EXISTS last_retry_at TEXT;
        CREATE INDEX IF NOT EXISTS idx_strategy_trade_prediction_outcomes_retry
            ON strategy_trade_prediction_outcomes(score_version, score_status, retry_attempts);

        CREATE TABLE IF NOT EXISTS prediction_executions (
            id TEXT PRIMARY KEY,
            prediction_id TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            stock_code TEXT NOT NULL,
            prediction_as_of TEXT,
            target_trading_date TEXT,
            action TEXT NOT NULL CHECK (action IN ('ordered', 'abstained')),
            reason TEXT,
            calibrated_confidence REAL,
            calibration_model_hash TEXT,
            raw_confidence REAL,
            paper_order_id INTEGER,
            signal_id TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_prediction_executions_prediction
            ON prediction_executions(prediction_id, action);
        CREATE INDEX IF NOT EXISTS idx_prediction_executions_target
            ON prediction_executions(target_trading_date, action);

        ALTER TABLE prediction_executions ADD COLUMN IF NOT EXISTS execution_result TEXT;

        CREATE TABLE IF NOT EXISTS calibration_models (
            model_hash TEXT PRIMARY KEY,
            strategy_family TEXT NOT NULL,
            method TEXT NOT NULL,
            feature_version TEXT NOT NULL,
            fit_start TEXT NOT NULL,
            fit_end TEXT NOT NULL,
            n_train INTEGER NOT NULL,
            n_holdout INTEGER NOT NULL,
            base_rate_train REAL NOT NULL,
            brier_holdout REAL,
            brier_baseline REAL NOT NULL,
            ece_holdout REAL,
            status TEXT NOT NULL,
            reason_code TEXT,
            params_json TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_calibration_models_status
            ON calibration_models(status, strategy_family);    """)
