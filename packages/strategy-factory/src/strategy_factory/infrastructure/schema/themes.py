"""Event clusters, theme graph, task lineage, outbox and market internals."""


async def init_themes(conn) -> None:
    # 35.2 策略工厂事件簇 / 主题 / 暴露 / 信号
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_event_clusters (
            id INTEGER PRIMARY KEY,
            event_id TEXT NOT NULL UNIQUE,
            event_type TEXT DEFAULT 'macro',
            event_name TEXT NOT NULL,
            event_scope TEXT DEFAULT 'market',
            summary TEXT,
            direction TEXT DEFAULT 'neutral',
            intensity REAL DEFAULT 0,
            horizon TEXT DEFAULT 'swing_5_20d',
            confidence REAL DEFAULT 0,
            source_count INTEGER DEFAULT 0,
            source_types TEXT DEFAULT '[]',
            entities TEXT DEFAULT '[]',
            commodities TEXT DEFAULT '[]',
            regions TEXT DEFAULT '[]',
            themes TEXT DEFAULT '[]',
            evidence TEXT DEFAULT '{}',
            occurred_at TEXT,
            last_seen_at TEXT DEFAULT CURRENT_TIMESTAMP,
            status TEXT DEFAULT 'active',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_event_clusters_status ON strategy_factory_event_clusters(status, last_seen_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_event_clusters_type ON strategy_factory_event_clusters(event_type, last_seen_at DESC);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_theme_definitions (
            id INTEGER PRIMARY KEY,
            theme_code TEXT NOT NULL UNIQUE,
            theme_name TEXT NOT NULL,
            parent_theme_code TEXT,
            description TEXT,
            direction_rule TEXT,
            aliases TEXT DEFAULT '[]',
            metadata TEXT DEFAULT '{}',
            active INTEGER DEFAULT TRUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_theme_definitions_active ON strategy_factory_theme_definitions(active, theme_code);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_company_theme_exposures (
            id INTEGER PRIMARY KEY,
            symbol TEXT NOT NULL,
            theme_code TEXT NOT NULL,
            exposure_type TEXT DEFAULT 'revenue',
            direction TEXT DEFAULT 'positive',
            exposure_score REAL DEFAULT 0,
            evidence TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(symbol, theme_code, exposure_type)
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_company_theme_exposures_theme ON strategy_factory_company_theme_exposures(theme_code, exposure_score DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_company_theme_exposures_symbol ON strategy_factory_company_theme_exposures(symbol, updated_at DESC);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_event_signals (
            id INTEGER PRIMARY KEY,
            event_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            theme_code TEXT NOT NULL DEFAULT '',
            direction TEXT DEFAULT 'positive',
            theme_score REAL DEFAULT 0,
            exposure_score REAL DEFAULT 0,
            price_confirm_score REAL DEFAULT 0,
            flow_confirm_score REAL DEFAULT 0,
            fundamental_confirm_score REAL DEFAULT 0,
            final_score REAL DEFAULT 0,
            rationale TEXT,
            evidence TEXT DEFAULT '{}',
            observed_at TEXT DEFAULT CURRENT_TIMESTAMP,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(event_id, symbol, theme_code)
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_event_signals_event ON strategy_factory_event_signals(event_id, final_score DESC, observed_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_event_signals_symbol ON strategy_factory_event_signals(symbol, observed_at DESC);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_task_evidence (
            id INTEGER PRIMARY KEY,
            task_key TEXT NOT NULL,
            event_id TEXT,
            theme_code TEXT DEFAULT '',
            symbol TEXT,
            evidence_type TEXT NOT NULL,
            weight REAL DEFAULT 0,
            evidence_payload TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_task_evidence_task ON strategy_factory_task_evidence(task_key, created_at DESC);"
    )

    # =========================================================================
    # PR-1: 事件驱动主题联动 · 主题图 schema (2026-05-14)
    # =========================================================================

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_theme_nodes (
            theme_code TEXT PRIMARY KEY,
            theme_name TEXT NOT NULL,
            parent_theme_code TEXT,
            breadth TEXT NOT NULL DEFAULT 'medium',
            default_horizon TEXT NOT NULL DEFAULT 'swing_5_20d',
            aliases TEXT DEFAULT '[]',
            industry_tags TEXT DEFAULT '[]',
            description TEXT,
            shock_detection_profile TEXT NOT NULL DEFAULT 'fast',
            benchmark_index_code TEXT DEFAULT '000300',
            manual_locked INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_by TEXT
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_theme_nodes_active ON strategy_factory_theme_nodes(is_active, theme_code);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_theme_edges (
            edge_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_theme_code TEXT NOT NULL,
            target_theme_code TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            direction_sign INTEGER NOT NULL,
            magnitude_factor REAL NOT NULL DEFAULT 0.5,
            lag_days INTEGER NOT NULL DEFAULT 0,
            confidence REAL NOT NULL DEFAULT 0.5,
            confidence_source TEXT NOT NULL DEFAULT 'manual',
            manual_confidence_backup REAL,
            manual_magnitude_backup REAL,
            manual_locked INTEGER NOT NULL DEFAULT 0,
            last_regression_at TEXT,
            evidence TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_by TEXT,
            UNIQUE(source_theme_code, target_theme_code, relation_type)
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_theme_edges_source ON strategy_factory_theme_edges(source_theme_code) WHERE is_active = 1;"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_theme_edges_target ON strategy_factory_theme_edges(target_theme_code) WHERE is_active = 1;"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_event_injections (
            event_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            event_name TEXT NOT NULL,
            event_type TEXT NOT NULL,
            direction TEXT,
            confidence REAL NOT NULL,
            intensity REAL NOT NULL,
            horizon TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'theme',
            primary_themes TEXT NOT NULL DEFAULT '[]',
            rationale TEXT,
            evidence TEXT,
            valid_from TEXT NOT NULL,
            valid_until TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_review',
            operator_id TEXT,
            approver_id TEXT,
            approved_at TEXT,
            actual_outcome TEXT,
            outcome_notes TEXT,
            outcome_recorded_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_event_injections_status ON strategy_factory_event_injections(status, valid_until);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_event_injections_source ON strategy_factory_event_injections(source, created_at DESC);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_event_task_lineage (
            lineage_id INTEGER PRIMARY KEY AUTOINCREMENT,
            dedupe_key TEXT,
            event_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            theme_code TEXT NOT NULL,
            impact_direction TEXT NOT NULL,
            impact_magnitude REAL NOT NULL,
            target_symbols TEXT NOT NULL DEFAULT '[]',
            target_count INTEGER NOT NULL,
            breadth_resolved TEXT NOT NULL,
            generated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            gate_1_passed INTEGER,
            gate_2_passed INTEGER,
            gate_3_passed INTEGER,
            strategies_submitted INTEGER DEFAULT 0
        );
    """)
    await conn.execute(
        "ALTER TABLE strategy_factory_event_task_lineage ADD COLUMN IF NOT EXISTS dedupe_key TEXT;"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_event_task_lineage_dedupe ON strategy_factory_event_task_lineage(dedupe_key);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_event_task_lineage_event ON strategy_factory_event_task_lineage(event_id, generated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_event_task_lineage_task ON strategy_factory_event_task_lineage(task_id);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_theme_exposure (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            theme_code TEXT NOT NULL,
            exposure_score REAL NOT NULL DEFAULT 0,
            industry_match_level INTEGER DEFAULT 0,
            name_match_score REAL DEFAULT 0,
            mainbz_match_score REAL DEFAULT 0,
            historical_beta REAL DEFAULT 0,
            evidence TEXT DEFAULT '{}',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(symbol, theme_code)
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_theme_exposure_theme ON strategy_factory_theme_exposure(theme_code, exposure_score DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_theme_exposure_symbol ON strategy_factory_theme_exposure(symbol);"
    )

    # ---------------------------------------------------------------------
    # PR-B1 (2026-05-24): 事件驱动 outbox 消费状态旁路表
    #
    # 方案 §6 Phase 0 + §8 决议：v1 直接复用 strategy_domain_events 作为
    # append-only outbox 基底。但孵化工厂已经在该表上密集写入（intake/
    # hit_rate/accelerator/alert/feedback 五个 writer，生产 ~5,783 行），
    # 不应该给热写表加新列。改为独立旁路表，按 (event_id, theme_code,
    # target_symbols_signature) 维度记录消费状态：
    #
    #   - dedupe_key       : 上层（event_task_generator / publisher）算出的稳
    #                        定消费指纹，主键即去重边界。
    #   - source_event_id  : 关联到 strategy_factory_event_injections.event_id
    #                        或 strategy_domain_events.id（不强制外键，避免
    #                        循环依赖）。
    #   - status           : pending / processing / processed / failed / abandoned
    #   - attempts         : 当前重试次数（publisher 单 worker 串行扫描时累加）
    #   - last_error       : 最近一次失败原因
    #   - claimed_at / processed_at / failed_at : 时间审计三元组
    # 设计原则：
    #   - 不复制业务字段（event_name/intensity 等），始终通过 dedupe_key 反查源表
    #   - 主键 dedupe_key 让幂等约束在 SQLite 层强制
    #   - 不影响孵化工厂对 strategy_domain_events 的现有写入热路径
    # ---------------------------------------------------------------------
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_event_outbox_state (
            dedupe_key TEXT PRIMARY KEY,
            source_event_id TEXT NOT NULL,
            theme_code TEXT,
            event_type TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            claimed_at TEXT,
            processed_at TEXT,
            failed_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_event_outbox_state_status "
        "ON strategy_factory_event_outbox_state(status, created_at);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_event_outbox_state_source "
        "ON strategy_factory_event_outbox_state(source_event_id, status);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_task_evidence_event ON strategy_factory_task_evidence(event_id, theme_code, created_at DESC);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_market_internals (
            id INTEGER PRIMARY KEY,
            snapshot_date TEXT NOT NULL UNIQUE,
            engine TEXT DEFAULT 'local_db_rule_v1',
            symbol_count INTEGER DEFAULT 0,
            trend_up_count INTEGER DEFAULT 0,
            trend_down_count INTEGER DEFAULT 0,
            avg_return_5d REAL DEFAULT 0,
            avg_return_20d REAL DEFAULT 0,
            avg_volume_ratio REAL DEFAULT 1,
            breadth_score REAL DEFAULT 0,
            margin_proxy_5d_change_pct REAL DEFAULT 0,
            hot_sectors TEXT DEFAULT '[]',
            cold_sectors TEXT DEFAULT '[]',
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_factory_market_internals_date ON strategy_factory_market_internals(snapshot_date DESC);"
    )
