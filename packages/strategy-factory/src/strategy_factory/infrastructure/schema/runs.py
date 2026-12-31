"""Factory runs, artifacts, scheduler state, dispatches and worker ledger."""

RECEIPT_INDEXES = {
    "idx_strategy_factory_run_artifacts_run_id": "CREATE INDEX IF NOT EXISTS idx_strategy_factory_run_artifacts_run_id ON strategy_factory_run_artifacts(run_id, created_at DESC);",
    "idx_strategy_factory_run_artifacts_type": "CREATE INDEX IF NOT EXISTS idx_strategy_factory_run_artifacts_type ON strategy_factory_run_artifacts(artifact_type, created_at DESC);",
    "idx_strategy_factory_scheduler_state_updated_at": "CREATE INDEX IF NOT EXISTS idx_strategy_factory_scheduler_state_updated_at ON strategy_factory_scheduler_state(updated_at DESC);",
}


async def init_runs(conn) -> None:
    # 35. 策略工厂运行历史
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_runs (
            id INTEGER PRIMARY KEY,
            run_id TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            elapsed_seconds REAL DEFAULT 0,
            execution_mode TEXT DEFAULT 'legacy_primary',
            engine_version TEXT DEFAULT 'strategy_factory.v2',
            parity_status TEXT,
            summary TEXT DEFAULT '{}',
            stages TEXT DEFAULT '{}',
            snapshot_summary TEXT DEFAULT '{}',
            artifact_refs TEXT DEFAULT '[]',
            parity_result TEXT DEFAULT '{}',
            error TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "ALTER TABLE strategy_factory_runs ADD COLUMN IF NOT EXISTS execution_mode TEXT DEFAULT 'legacy_primary';"
    )
    await conn.execute(
        "ALTER TABLE strategy_factory_runs ADD COLUMN IF NOT EXISTS engine_version TEXT DEFAULT 'strategy_factory.v2';"
    )
    await conn.execute(
        "ALTER TABLE strategy_factory_runs ADD COLUMN IF NOT EXISTS parity_status TEXT;"
    )
    await conn.execute(
        "ALTER TABLE strategy_factory_runs ADD COLUMN IF NOT EXISTS artifact_refs TEXT DEFAULT '[]';"
    )
    await conn.execute(
        "ALTER TABLE strategy_factory_runs ADD COLUMN IF NOT EXISTS parity_result TEXT DEFAULT '{}';"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_runs_started_at ON strategy_factory_runs(started_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_runs_status ON strategy_factory_runs(status, started_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_runs_execution_mode ON strategy_factory_runs(execution_mode, started_at DESC);"
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_run_artifacts (
            id INTEGER PRIMARY KEY,
            run_id TEXT NOT NULL,
            artifact_type TEXT NOT NULL,
            artifact_version TEXT NOT NULL,
            payload_json TEXT DEFAULT '{}',
            payload_hash TEXT,
            storage_mode TEXT DEFAULT 'inline_json',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(RECEIPT_INDEXES["idx_strategy_factory_run_artifacts_run_id"])
    await conn.execute(RECEIPT_INDEXES["idx_strategy_factory_run_artifacts_type"])

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_scheduler_state (
            state_key TEXT PRIMARY KEY,
            payload_json TEXT DEFAULT '{}',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        RECEIPT_INDEXES["idx_strategy_factory_scheduler_state_updated_at"]
    )

    await conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_factory_dispatches (
            id INTEGER PRIMARY KEY,
            dispatch_id TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL,
            execution_mode TEXT DEFAULT 'legacy_primary',
            requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            started_at TEXT,
            completed_at TEXT,
            run_id TEXT,
            message TEXT,
            error TEXT,
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
    """)
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_dispatches_requested_at ON strategy_factory_dispatches(requested_at DESC);"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_strategy_factory_dispatches_status ON strategy_factory_dispatches(status, requested_at DESC);"
    )

    # 35.1 Cross-factory control-plane ledger.  The legacy Strategy Factory
    # run/dispatch tables above remain the domain audit source for old callers.
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS factory_run_ledger (
            run_id TEXT PRIMARY KEY,
            factory_name TEXT NOT NULL,
            status TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'once',
            request_id TEXT,
            idempotency_key TEXT NOT NULL,
            execution_owner TEXT NOT NULL DEFAULT 'aiask_factory_worker',
            owner_id TEXT,
            phase TEXT,
            requested_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            heartbeat_at TEXT,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            pid INTEGER,
            exit_code INTEGER,
            params_json TEXT NOT NULL DEFAULT '{}',
            summary_json TEXT NOT NULL DEFAULT '{}',
            evidence_refs_json TEXT NOT NULL DEFAULT '[]',
            quality_flags_json TEXT NOT NULL DEFAULT '[]',
            blockers_json TEXT NOT NULL DEFAULT '[]',
            error TEXT,
            raw_status TEXT,
            worker_started_at TEXT,
            worker_command TEXT,
            failure_kind TEXT,
            stderr_tail TEXT,
            contract_version TEXT NOT NULL DEFAULT 'aiask.factory_run.v1',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(factory_name, idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS idx_factory_run_ledger_factory_requested
            ON factory_run_ledger(factory_name, requested_at DESC);
        CREATE INDEX IF NOT EXISTS idx_factory_run_ledger_status_requested
            ON factory_run_ledger(status, requested_at DESC);

        CREATE TABLE IF NOT EXISTS factory_run_locks (
            factory_name TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            acquired_at TEXT NOT NULL,
            heartbeat_at TEXT NOT NULL,
            expires_at_epoch REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_factory_run_locks_expiry
            ON factory_run_locks(expires_at_epoch);
    """)

    # 35.1.1 兼容旧库：补齐 worker 可诊断列。worker 子进程此前把 stdout/stderr
    # 丢给 DEVNULL，启动失败(如 ModuleNotFoundError)不留任何痕迹，run 会永久停在
    # queued。这些列让"启动失败/超时/业务 partial/成功"在账本里可区分。
    await conn.execute(
        "ALTER TABLE factory_run_ledger ADD COLUMN IF NOT EXISTS worker_started_at TEXT;"
    )
    await conn.execute(
        "ALTER TABLE factory_run_ledger ADD COLUMN IF NOT EXISTS worker_command TEXT;"
    )
    await conn.execute(
        "ALTER TABLE factory_run_ledger ADD COLUMN IF NOT EXISTS failure_kind TEXT;"
    )
    await conn.execute(
        "ALTER TABLE factory_run_ledger ADD COLUMN IF NOT EXISTS stderr_tail TEXT;"
    )
