"""Quality reports, execution and closure snapshots, status and domain events."""


async def init_evidence(conn) -> None:
    # 33. 策略质检报告
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_quality_reports (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
            report_type TEXT NOT NULL DEFAULT 'submission',
            passed INTEGER DEFAULT FALSE,
            summary TEXT DEFAULT '{}',
            quality_gate TEXT DEFAULT '{}',
            validation_report TEXT DEFAULT '{}',
            risk_report TEXT DEFAULT '{}',
            dedup_report TEXT DEFAULT '{}',
            backtest_metrics TEXT DEFAULT '{}',
            snapshot TEXT DEFAULT '{}',
            measurement_contract TEXT NOT NULL DEFAULT 'pre_fix_unverified',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(strategy_id, report_type)
        );
    """)

    # 兼容旧库：为质量报告补 provenance 列。
    #
    # 库里已有的 179 份报告由此后被修掉的代码产出，而数字仍以"测量值"呈现：
    # 每一份的 stress_loss_percent 都是 -20.0（压力路径把缺失的 beta 默认成 1.0，
    # 而门禁比较的是 <= -25.0，这条检查永不可能触发）；其中 8 份 var_percent 为
    # 0.0（调用方把缺失的键读成了零，而 0.0 能静默通过 var_percent_max = 4.5）。
    # 修代码不会修数据，schema 此前也无法区分这两者。默认值把既有行标记为未验证，
    # 此后写入的行携带写入方所依据的契约 id，消费方据此判断手里是哪一种。
    #
    # 刻意不重算：底层行情数据停在 2026-07-23，重跑流水线需要先补三个月数据。
    # 标记是当下诚实的一步。
    #
    # 放在这里而非 app_core_migrations/：那个迁移集在 _init_tables 中先于
    # strategy_runtime 域 DDL 执行，彼时本表尚不存在（ALTER 会报 no such table）。
    # app_core 迁移集的语义是自建自管，只 CREATE 自己的表。
    await conn.execute(
        "ALTER TABLE strategy_quality_reports ADD COLUMN IF NOT EXISTS measurement_contract TEXT NOT NULL DEFAULT 'pre_fix_unverified';"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_execution_audit_snapshots (
            strategy_id TEXT PRIMARY KEY REFERENCES strategies(id) ON DELETE CASCADE,
            snapshot_id TEXT NOT NULL UNIQUE,
            as_of_date TEXT,
            source_run_id TEXT,
            factory_run_id TEXT,
            correlation_id TEXT,
            trace_id TEXT,
            submission_lane TEXT,
            parent_task_run_id TEXT,
            source_action TEXT,
            verdict_status TEXT NOT NULL DEFAULT 'missing',
            verdict_reasons TEXT DEFAULT '[]',
            execution_hard_gate_passed INTEGER DEFAULT FALSE,
            verification TEXT DEFAULT '{}',
            acceptance TEXT DEFAULT '{}',
            audit_summary TEXT DEFAULT '{}',
            snapshot TEXT DEFAULT '{}',
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_closure_snapshots (
            strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
            snapshot_type TEXT NOT NULL,
            snapshot_id TEXT NOT NULL UNIQUE,
            as_of_date TEXT,
            source_run_id TEXT,
            factory_run_id TEXT,
            correlation_id TEXT,
            trace_id TEXT,
            submission_lane TEXT,
            parent_task_run_id TEXT,
            source_action TEXT,
            snapshot TEXT DEFAULT '{}',
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(strategy_id, snapshot_type)
        );
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_topn_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            as_of_date TEXT,
            trace_id TEXT,
            correlation_id TEXT,
            source_action TEXT,
            universe_count INTEGER DEFAULT 0,
            eligible_count INTEGER DEFAULT 0,
            topn_n INTEGER DEFAULT 20,
            selection_rules TEXT DEFAULT '{}',
            constituents TEXT DEFAULT '[]',
            portfolio_candidate_id TEXT,
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_full_market_scores (
            id INTEGER PRIMARY KEY,
            run_id TEXT NOT NULL,
            snapshot_id TEXT NOT NULL,
            as_of_date TEXT,
            trace_id TEXT,
            correlation_id TEXT,
            code TEXT NOT NULL,
            rank INTEGER NOT NULL,
            composite_score REAL DEFAULT 0,
            industry TEXT,
            market_cap REAL,
            component_scores TEXT DEFAULT '{}',
            family_candidates TEXT DEFAULT '[]',
            eligible INTEGER DEFAULT TRUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(run_id, code)
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_quality_reports_sid ON strategy_quality_reports(strategy_id, updated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_execution_audit_snapshots_as_of ON strategy_execution_audit_snapshots(as_of_date DESC, updated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_execution_audit_snapshots_correlation ON strategy_execution_audit_snapshots(correlation_id, updated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_execution_audit_snapshots_factory_run ON strategy_execution_audit_snapshots(factory_run_id, updated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_closure_snapshots_as_of ON strategy_closure_snapshots(snapshot_type, as_of_date DESC, updated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_closure_snapshots_correlation ON strategy_closure_snapshots(correlation_id, updated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_closure_snapshots_factory_run ON strategy_closure_snapshots(factory_run_id, updated_at DESC);"
    )
    await conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_strategy_factory_topn_snapshots_run_id ON strategy_factory_topn_snapshots(run_id);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_topn_snapshots_as_of ON strategy_factory_topn_snapshots(as_of_date DESC, updated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_topn_snapshots_correlation ON strategy_factory_topn_snapshots(correlation_id, updated_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_full_market_scores_run_id ON strategy_factory_full_market_scores(run_id, rank ASC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_full_market_scores_snapshot ON strategy_factory_full_market_scores(snapshot_id, rank ASC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_full_market_scores_code ON strategy_factory_full_market_scores(code, as_of_date DESC);"
    )

    # 34. 策略状态事件（轻量 append-only 审计流）
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_status_events (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
            from_status TEXT,
            to_status TEXT NOT NULL,
            event_type TEXT NOT NULL DEFAULT 'status_change',
            actor_id TEXT DEFAULT 'system',
            reason TEXT,
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_status_events_sid ON strategy_status_events(strategy_id, created_at DESC);"
    )
    await conn.execute("""
        UPDATE strategy_status_events SET from_status = 'listed' WHERE from_status = 'published';
    """)
    await conn.execute("""
        UPDATE strategy_status_events SET to_status = 'listed' WHERE to_status = 'published';
    """)
    await conn.execute("""
        DELETE FROM strategy_status_events
        WHERE event_type = 'status_change'
          AND from_status = 'listed'
          AND to_status = 'listed';
    """)

    # 34.1 策略领域事件（通用 append-only 事件流 / outbox 基础）
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_domain_events (
            id INTEGER PRIMARY KEY,
            strategy_id TEXT REFERENCES strategies(id) ON DELETE CASCADE,
            aggregate_type TEXT NOT NULL DEFAULT 'strategy',
            aggregate_id TEXT,
            event_type TEXT NOT NULL,
            source TEXT DEFAULT 'system',
            severity TEXT DEFAULT 'info',
            correlation_id TEXT,
            payload TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_domain_events_sid ON strategy_domain_events(strategy_id, created_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_domain_events_aggregate ON strategy_domain_events(aggregate_type, aggregate_id, created_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_domain_events_type ON strategy_domain_events(event_type, created_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_domain_events_correlation ON strategy_domain_events(correlation_id, created_at DESC);"
    )
