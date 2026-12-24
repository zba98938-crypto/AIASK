"""Legacy status normalization, lineage and daily inputs."""


async def init_lineage(conn) -> None:
    # 29.1 向后兼容：published -> listed 迁移
    await conn.execute("""
        UPDATE strategies SET status = 'listed' WHERE status = 'published';
    """)

    # 30. 策略血统表（策略工厂溯源）
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_lineage (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL,
            parent_id TEXT,
            spawn_reason TEXT NOT NULL,
            birth_regime TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_lineage_sid ON strategy_lineage(strategy_id);")

    # 31. 策略淘汰日志
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_elimination_log (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL,
            elimination_date TEXT NOT NULL,
            red_flags TEXT DEFAULT '[]',
            reason TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute("CREATE INDEX IF NOT EXISTS idx_elim_sid ON strategy_elimination_log(strategy_id);")

    # 32. 每日快照历史（策略工厂输入数据）
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_snapshot_history (
            id INTEGER PRIMARY KEY,
            snapshot_date TEXT NOT NULL UNIQUE,
            fear_greed_index INTEGER,
            fg_components TEXT DEFAULT '{}',
            factor_ic TEXT DEFAULT '{}',
            factor_ic_trend TEXT DEFAULT '{}',
            factor_research TEXT DEFAULT '{}',
            north_fund_3d_net REAL,
            margin_5d_change_pct REAL,
            hot_sectors TEXT DEFAULT '[]',
            cold_sectors TEXT DEFAULT '[]',
            listed_count INTEGER DEFAULT 0,
            category_counts TEXT DEFAULT '{}',
            summary TEXT DEFAULT '{}',
            completeness TEXT DEFAULT '{}',
            sources TEXT DEFAULT '{}',
            parameter_distribution_samples TEXT DEFAULT '[]',
            parameter_distribution_summary TEXT DEFAULT '{}',
            failure_reasons TEXT DEFAULT '[]',
            missing_fields TEXT DEFAULT '[]',
            degraded INTEGER DEFAULT FALSE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS summary TEXT DEFAULT '{}';
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS completeness TEXT DEFAULT '{}';
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS factor_research TEXT DEFAULT '{}';
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS sources TEXT DEFAULT '{}';
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS parameter_distribution_samples TEXT DEFAULT '[]';
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS parameter_distribution_summary TEXT DEFAULT '{}';
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS failure_reasons TEXT DEFAULT '[]';
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS missing_fields TEXT DEFAULT '[]';
    """)
    await conn.execute("""
        ALTER TABLE daily_snapshot_history
        ADD COLUMN IF NOT EXISTS degraded INTEGER DEFAULT FALSE;
    """)
