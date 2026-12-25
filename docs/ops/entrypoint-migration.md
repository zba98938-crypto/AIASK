# 20c852e 入口迁移清单

在项目根目录选择解释器。源码检出先执行：

```bash
export AIASK_PROJECT_ROOT="$PWD"
export AIASK_FACTORY_PYTHON=/opt/miniconda3/envs/aiask/bin/python
. ./scripts/project_runtime.sh
"$AIASK_FACTORY_PYTHON" -B -m strategy_factory.cli.supervisor --dry-run
```

表中省略解释器，Python 脚本或 `-m` 前加同一个解释器。安装包直接使用其独立解释器运行模块，不注入源码。外部定时任务需同步更新，旧路径无过渡期；不要同时启动新旧任务。510300 的旧研究入口与动态脚本加载器已删除，策略规格继续使用原验证契约，既有报告可用 `load_bundle_summary` 读取，复现旧研究请切回[原环境](../development/refactor-baseline.md)。

| 已移除或迁移 | 新路径或参数 |
| --- | --- |
| `packages/akshare-mcp/scripts/check_dependency_consistency.py` | `scripts/dependencies/profiles.py check` |
| `packages/akshare-mcp/scripts/compact_strategy_factory_json.py` | `packages/aiask-quant-core/scripts/compact_strategy_factory_json.py` |
| `packages/akshare-mcp/scripts/run_incubation_factory.py` | `-m strategy_factory.cli.run_incubation_factory` |
| `packages/akshare-mcp/scripts/run_signal_tracker.py` | `-m strategy_factory.cli.run_signal_tracker` |
| `scripts/_db_sync_common.py` | `scripts/data/sync/_db_sync_common.py` |
| `scripts/aiask_readiness.py` | `scripts/diagnostics/aiask_readiness.py` |
| `scripts/aiask_venv_bootstrap.py` | `scripts/dependencies/aiask_venv_bootstrap.py` |
| `scripts/audit_sync_core_market_data.py` | `-m akshare_mcp.cli.audit_sync_core_market_data` |
| `scripts/audit_sync_factor_context_data.py` | `-m akshare_mcp.cli.audit_sync_factor_context_data` |
| `scripts/backfill_classic_factor_ic.py` | `scripts/data/backfill/backfill_classic_factor_ic.py` |
| `scripts/backfill_hitrate_stuck_outcomes.py` | `scripts/data/backfill/backfill_hitrate_stuck_outcomes.py` |
| `scripts/backfill_north_fund_em.py` | `scripts/data/backfill/backfill_north_fund_em.py` |
| `scripts/backfill_p0_data.py` | `scripts/data/backfill/backfill_p0_data.py` |
| `scripts/backfill_stock_basic_metrics.py` | `scripts/data/backfill/backfill_stock_basic_metrics.py` |
| `scripts/backfill_stock_profiles.py` | `scripts/data/backfill/backfill_stock_profiles.py` |
| `scripts/check_contract_fields.py` | `scripts/diagnostics/check_contract_fields.py` |
| `scripts/check_evidence.py` | `scripts/diagnostics/check_evidence.py` |
| `scripts/check_factory_architecture.py` | `scripts/testing/check_factory_architecture.py` |
| `scripts/check_local_install.py` | `scripts/diagnostics/check_local_install.py` |
| `scripts/check_skill_artifacts.py` | `scripts/testing/check_skill_artifacts.py` |
| `scripts/data/sync/audit_sync_core_market_data.py` | `-m akshare_mcp.cli.audit_sync_core_market_data` |
| `scripts/data/sync/audit_sync_factor_context_data.py` | `-m akshare_mcp.cli.audit_sync_factor_context_data` |
| `scripts/data/sync/db_sync_tdx.py` | `scripts/data/sync/db_sync.py --source tdx` |
| `scripts/data/sync/free_data_daily_sync.py` | `-m akshare_mcp.cli.free_data_daily_sync` |
| `scripts/db_init.py` | `scripts/ops/maintenance/db_init.py` |
| `scripts/db_sync.py` | `scripts/data/sync/db_sync.py` |
| `scripts/db_sync_tdx.py` | `scripts/data/sync/db_sync.py --source tdx` |
| `scripts/diagnostics/monitor_position_aging.py` | `scripts/monitoring/monitor_position_aging.py` |
| `scripts/diagnostics/monitor_signal_alignment.py` | `scripts/monitoring/monitor_signal_alignment.py` |
| `scripts/factories/README.md` | `docs/archive/factory-entrypoints-20c852e.md` |
| `scripts/factories/README_DIAGNOSTICS.md` | `docs/archive/factory-diagnostics-20c852e.md` |
| `scripts/factories/check_four_factories_readiness.py` | `scripts/diagnostics/factories/check_four_factories_readiness.py` |
| `scripts/factories/check_strategy_holdout.py` | `scripts/monitoring/check_strategy_holdout.py` |
| `scripts/factories/diagnose_factory_health.py` | `scripts/monitoring/diagnose_factory_health.py` |
| `scripts/factories/monitor_factory_quality.py` | `scripts/monitoring/monitor_factory_quality.py` |
| `scripts/factories/run_all_factories.py` | `-m strategy_factory.cli.supervisor` |
| `scripts/factories/run_daily_market_sync.py` | `-m akshare_mcp.cli.run_daily_market_sync` |
| `scripts/factories/run_factor_mining_factory.py` | `-m strategy_factory.cli.run_factor_mining_factory` |
| `scripts/factories/run_factor_scheduler.py` | `-m akshare_mcp.cli.run_factor_scheduler` |
| `scripts/factories/run_incubation_factory.py` | `-m strategy_factory.cli.run_incubation_factory` |
| `scripts/factories/run_incubation_once.py` | `-m strategy_factory.cli.run_incubation_factory --manual-once` |
| `scripts/factories/run_market_event_ingest.py` | `-m strategy_factory.cli.run_market_event_ingest` |
| `scripts/factories/run_signal_tracker.py` | `-m strategy_factory.cli.run_signal_tracker` |
| `scripts/factories/run_strategy_factory.py` | `-m strategy_factory.cli.run_strategy_factory` |
| `scripts/factories/run_strategy_factory_quality_session.py` | `-m strategy_factory.cli.run_strategy_factory_quality_session` |
| `scripts/factories/run_three_factories.py` | `-m strategy_factory.cli.supervisor` |
| `scripts/factories/run_three_factories_24h.ps1` | `scripts/ops/factories/start_supervisor_24h.ps1` |
| `scripts/factories/seal_strategy_holdout.py` | `scripts/ops/factories/seal_strategy_holdout.py` |
| `scripts/free_data_daily_sync.py` | `-m akshare_mcp.cli.free_data_daily_sync` |
| `scripts/organize_tdx_quant_docs.mjs` | `scripts/data/probes/tdx/organize_tdx_quant_docs.mjs` |
| `scripts/quick_check.py` | `scripts/diagnostics/quick_check.py` |
| `scripts/reclaim_stale_task_runs.py` | `scripts/ops/maintenance/reclaim_stale_task_runs.py` |
| `scripts/run_matrix_planner_dryrun.py` | `scripts/testing/scenarios/run_matrix_planner_dryrun.py` |
| `scripts/run_tdx_sync.py` | `scripts/data/sync/run_tdx_sync.py` |
| `scripts/run_theme_regression_backtest.py` | `scripts/testing/scenarios/run_theme_regression_backtest.py` |
| `scripts/skill_coverage_audit.py` | `scripts/testing/skill_coverage_audit.py` |
| `scripts/start_factories_daemon.py` | `scripts/ops/factories/start_factories_daemon.py` |
| `scripts/stop_factories_daemon.py` | `scripts/ops/factories/stop_factories_daemon.py` |
| `scripts/strategy-execution-audit-acceptance.py` | `scripts/testing/strategy-execution-audit-acceptance.py` |
| `scripts/strategy-incubation-history-replay.py` | `scripts/testing/scenarios/strategy-incubation-history-replay.py` |
| `scripts/sync_market_fundamentals.py` | `scripts/data/sync/sync_market_fundamentals.py` |
| `scripts/sync_market_universe.py` | `scripts/data/sync/sync_market_universe.py` |
| `scripts/tdx_probe/` | `scripts/data/probes/tdx/` |
| `scripts/verify_contracts.py` | `scripts/diagnostics/verify_contracts.py` |
| `start_four_factories_24h.sh` | `scripts/ops/factories/start_quality_session_24h.sh` |
| `stop_all_factories.sh` | `scripts/ops/factories/stop_all_factories.sh` |
| `tdx_quant_docs/` | `docs/reference/tdx/` |
| `tools/monitor_position_aging.py` | `scripts/monitoring/monitor_position_aging.py` |
| `tools/monitor_signal_alignment.py` | `scripts/monitoring/monitor_signal_alignment.py` |

TDX 同步统一使用 `--source tdx`。将 `--all` 改为 `--full`，将 `--stocks`、`--calendar`、`--kline` 改为 `--type stocks`、`--type calendar`、`--type kline`。

质量会话只启动会话和轮次监控。主管启动策略、因子、孵化和市场事件四个运行体。SignalTracker 由伴随服务管理，停止主管或工厂不终止它。
