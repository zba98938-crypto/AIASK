"""Strategy catalog, metrics and marketplace records."""


async def init_catalog(conn) -> None:
    # 24. 策略超市表
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategies (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT,
            author_id TEXT DEFAULT 'default',
            strategy_type TEXT NOT NULL,
            params TEXT DEFAULT '{}',
            factor_weights TEXT DEFAULT '{}',
            status TEXT DEFAULT 'draft',
            tags TEXT DEFAULT '{}',
            backtest_artifact_id TEXT,
            subscriber_count INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_strategies_status ON strategies(status);
        CREATE INDEX IF NOT EXISTS idx_strategies_type ON strategies(strategy_type);
        CREATE INDEX IF NOT EXISTS idx_strategies_author ON strategies(author_id);

        CREATE TABLE IF NOT EXISTS strategy_metrics (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
            period TEXT DEFAULT 'all',
            total_return REAL,
            annual_return REAL,
            sharpe_ratio REAL,
            max_drawdown REAL,
            win_rate REAL,
            calmar_ratio REAL,
            trade_count INTEGER,
            computed_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, period)
        );

        CREATE TABLE IF NOT EXISTS strategy_reviews (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            rating INTEGER CHECK (rating >= 1 AND rating <= 5),
            comment TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, user_id)
        );
        CREATE INDEX IF NOT EXISTS idx_strategy_reviews_strategy ON strategy_reviews(strategy_id);

        CREATE TABLE IF NOT EXISTS strategy_subscriptions (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            status TEXT DEFAULT 'active',
            subscribed_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, user_id)
        );
        CREATE INDEX IF NOT EXISTS idx_strategy_subs_user ON strategy_subscriptions(user_id);

        CREATE TABLE IF NOT EXISTS strategy_paper_sessions (
            id TEXT PRIMARY KEY,
            strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            session_type TEXT NOT NULL DEFAULT 'personal_paper',
            source_strategy_id TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_used_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, strategy_id, session_type)
        );
        CREATE INDEX IF NOT EXISTS idx_strategy_paper_sessions_user
            ON strategy_paper_sessions(user_id, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_strategy_paper_sessions_strategy
            ON strategy_paper_sessions(strategy_id, updated_at DESC);
    """)
