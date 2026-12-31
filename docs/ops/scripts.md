# 运维脚本影响清单

从[文档导航](../README.md)进入。新部署优先使用[包内命令](../architecture/runtime.md)，运行前先核对[项目内路径](project-local-state.md)。此表说明代码可以做什么，不能证明依赖已安装、命令已执行或服务正在运行。历史脚本的默认路径、操作系统、外部插件和服务可能已经失效。

## 先选择合适的检查

- 只核对结构时，使用[只读 schema 审计](schema-audit.md)。只查持仓或信号时，优先使用 [diagnostics](../../scripts/diagnostics/README.md) 下两个监控命令，并显式传入已有的项目内副本。
- 查阅四列后再运行。分类覆盖明确参数、子进程和兼容入口允许的操作，按风险较高的路径登记。有条件的写入见最后一列。即使名为 `check`、`audit` 或 `dry_run`，也可能初始化数据库、写文件或调用服务。
- **数据库**栏中，**只读**表示使用只读连接，**查询**表示业务只查询但用普通连接，路径错误时可能建空库。**初始化**表示适配器可创建或更新结构。**写入**包括变更数据、迁移和删除。**副本**只对隔离库或副本写入。数据库文件、WAL 与 SHM 计入数据库栏。
- **文件**栏统计额外的报告、配置、安装物、备份、日志、PID 和目录。**可写**表示取决于参数或调用目标。常规解释器缓存、标准输出和调用者自行重定向不计。
- **网络**栏的**外部**表示调用外部来源，**本机**表示仅本机服务，**可能联网**表示受参数、供应商或配置影响，可连接客户端、数据源或计费模型。**无**表示在所述用途内未发现相应操作。任意 SQL、用户代码或外部插件须另行核查。
- **运行方式**区分单次任务、有结束条件的循环、常驻服务、可选常驻、停机命令、构建与辅助模块。**归档**表示只供查阅旧行为，即使留有可执行代码也不用于日常操作。

## 目录与兼容期

日常操作优先使用表内的实现路径。诊断在 [diagnostics](../../scripts/diagnostics/)，数据探测、同步和回填在 [data](../../scripts/data/)，维护与工厂操作在 [ops](../../scripts/ops/)，观测在 [monitoring](../../scripts/monitoring/)，验收和场景在 [testing](../../scripts/testing/)，旧版运行手册和 DEV-V1 原型在 [legacy](../../scripts/legacy/)。[deploy](../../deploy/) 中只放部署模板和配置，不是运行目录。

下表标为“兼容命令”的旧路径供命令行和模块启动使用，转发参数与退出码，不是业务函数的导入位置。测试和内部调用使用正式实现；已有部署使用的启动别名继续保留。替换本机或外部任务配置、核对参数和写入范围后，才能单独评估旧命令退役。历史记录中的日期、统计和权限约束按原版本解读。

## 检查覆盖范围

在仓库根目录执行下列离线检查。检查器只读目录与清单，不导入或调用被登记的脚本。

```bash
/opt/miniconda3/envs/aiask/bin/python -B scripts/diagnostics/check_script_inventory.py
```

覆盖 `scripts/`、`tools/` 和各包 `scripts/` 的 Python、Shell、PowerShell、批处理、SQL、JavaScript、TypeScript 和无扩展名可执行文件，含辅助模块、归档和兼容入口。另收录根目录、包根目录及 `deploy/` 的脚本。测试配置、包内业务模块、历史文档证据和部署配置模板另列在各自的目录中。检查器会报告遗漏、重复、失效路径、缺少说明和无效分类。新增入口或更改参数、调用目标时需人工复核行为并同步此表。

## 启动、停止与部署

| 相对仓库路径 | 数据库 | 文件 | 网络 | 运行方式 | 操作说明 |
|---|---|---|---|---|---|
| `deploy/launchd/render.py` | 无 | 写 | 无 | 单次 | 将显式的项目、运行目录和解释器写入两个 plist，不加载任务 |
| `start_four_factories_24h.sh` | 写入 | 写 | 可能联网 | 常驻 | 旧 24 小时入口，后台启动质量会话与轮次监控，保存 PID 和日志 |
| `stop_all_factories.sh` | 无 | 写 | 无 | 停机 | 终止匹配进程并清理 PID，执行前核实目标，不能当查询使用 |
| `scripts/start_factories_daemon.py` | 写入 | 写 | 可能联网 | 常驻 | 以脱离终端的方式启动四运行体 supervisor，落 PID 和日志 |
| `scripts/stop_factories_daemon.py` | 无 | 写 | 无 | 停机 | 向 supervisor 进程组发送 SIGTERM 并清理 PID 文件 |
| `scripts/ops/run_sidecars.py` | 写入 | 写 | 可能联网 | 常驻 | 监管因子调度、SignalTracker、日同步和 Agent HTTP，写 PID、状态和日志 |
| `scripts/run_mcp_stdio.py` | 写入 | 写 | 可能联网 | 常驻 | 兼容 MCP 启动器，创建运行目录后运行指定模块，副作用随模块和工具调用变化 |
| `packages/akshare-mcp/start_server.py` | 写入 | 写 | 可能联网 | 常驻 | 旧 AKShare 服务入口，按启动配置运行服务 |
| `scripts/ops/run_soak.sh` | 写入 | 写 | 可能联网 | 常驻 | 依赖旧宿主插件和解释器，包含后台启动、定时停机、查询和停止 |
| `scripts/factories/run_all_factories.py` | 写入 | 写 | 可能联网 | 常驻 | 转发至 strategy_factory.cli.supervisor，--dry-run 只打印计划 |
| `scripts/factories/run_three_factories.py` | 写入 | 写 | 可能联网 | 常驻 | 与 run_all_factories 相同的 supervisor 兼容入口 |
| `scripts/factories/run_three_factories_24h.ps1` | 写入 | 写 | 可能联网 | 常驻 | PowerShell 限时 supervisor，先校验项目内路径，DryRun 仍写计划与状态文件 |
| `scripts/factories/run_strategy_factory.py` | 写入 | 可写 | 可能联网 | 可常驻 | 转发至 strategy_factory.cli.run_strategy_factory，--once 执行一轮 |
| `scripts/factories/run_factor_mining_factory.py` | 写入 | 可写 | 可能联网 | 可常驻 | 转发至 strategy_factory.cli.run_factor_mining_factory，--once 执行一轮 |
| `scripts/factories/run_incubation_factory.py` | 写入 | 可写 | 可能联网 | 可常驻 | 转发至 strategy_factory.cli.run_incubation_factory，--daemon 常驻 |
| `scripts/factories/run_incubation_once.py` | 写入 | 可写 | 可能联网 | 单次 | 调用 run_incubation_factory.run_manual_once，手动单轮 |
| `scripts/factories/run_market_event_ingest.py` | 写入 | 可写 | 可能联网 | 可常驻 | 转发至 strategy_factory.cli.run_market_event_ingest，可选 --once、--no-network |
| `scripts/factories/run_signal_tracker.py` | 写入 | 可写 | 可能联网 | 可常驻 | 转发至 strategy_factory.cli.run_signal_tracker，默认常驻，--once 运行一次 |
| `scripts/factories/run_strategy_factory_quality_session.py` | 写入 | 写 | 可能联网 | 循环 | 转发至 strategy_factory.cli.run_strategy_factory_quality_session，执行工厂轮次并写报告 |
| `scripts/factories/run_factor_scheduler.py` | 写入 | 可写 | 可能联网 | 可常驻 | 转发至 akshare_mcp.cli.run_factor_scheduler，默认按日运行，--once 单轮 |
| `scripts/factories/run_daily_market_sync.py` | 写入 | 可写 | 可能联网 | 可常驻 | 转发至 akshare_mcp.cli.run_daily_market_sync，--daemon 常驻 |
| `packages/akshare-mcp/scripts/run_incubation_factory.py` | 写入 | 可写 | 可能联网 | 可常驻 | 包内旧路径，转发至 strategy_factory.cli.run_incubation_factory |
| `packages/akshare-mcp/scripts/run_signal_tracker.py` | 写入 | 可写 | 可能联网 | 可常驻 | 包内旧路径，转发至 strategy_factory.cli.run_signal_tracker |

## 环境、检查与构建

| 相对仓库路径 | 数据库 | 文件 | 网络 | 运行方式 | 操作说明 |
|---|---|---|---|---|---|
| `scripts/_cli_launcher.py` | 无 | 无 | 无 | 辅助 | 将源码检出和解释器信息传给兼容入口 |
| `scripts/_integration_paths.py` | 无 | 可写 | 无 | 辅助 | 查找解释器和项目路径，可按需创建运行目录 |
| `scripts/factories/_runner_bootstrap.py` | 无 | 无 | 无 | 辅助 | 向工厂兼容入口提供源码路径设置 |
| `scripts/project_runtime.sh` | 无 | 可写 | 无 | 辅助 | 可创建运行临时目录，在当前 shell 中导出项目路径、解释器搜索路径、临时和缓存目录 |
| `scripts/diagnostics/aiask_readiness.py` | 只读 | 无 | 无 | 单次 | 探测包、配置和本地库状态，使用子进程检查解释器 |
| `scripts/aiask_readiness.py` | 只读 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/diagnostics/aiask_readiness.py` |
| `scripts/dependencies/aiask_venv_bootstrap.py` | 无 | 写 | 可能联网 | 单次 | 旧隔离环境安装器，--dry-run 仅计划，常规安装可访问包索引 |
| `scripts/aiask_venv_bootstrap.py` | 无 | 写 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/dependencies/aiask_venv_bootstrap.py` |
| `scripts/check_local_install.py` | 只读 | 无 | 无 | 单次 | 子进程检查包导入与解释器，检查本地 SQLite 路径 |
| `scripts/dependencies/profiles.py` | 无 | 可写 | 可能联网 | 单次 | profiles.py 的 check 和 target 仅检查，export 写导出，resolve 访问索引并生成约束 |
| `packages/akshare-mcp/scripts/check_dependency_consistency.py` | 无 | 无 | 无 | 单次 | 兼容入口，只调用 profiles.py check |
| `packages/akshare-mcp/scripts/check_module_resolution.py` | 无 | 无 | 无 | 单次 | 复核包导入解析路径 |
| `packages/akshare-mcp/setup.py` | 无 | 可写 | 可能联网 | 构建 | 兼容 setuptools 构建入口，安装模式可解析外部依赖 |
| `packages/aiask-skills/hatch_build.py` | 无 | 写 | 无 | 构建 | Hatch 构建时生成技能资源与摘要 |
| `scripts/dependencies/install_advanced_calibration.py` | 无 | 写 | 可能联网 | 单次 | 安装可选校准与实验依赖，可输出报告 |
| `scripts/dependencies/install_hermes_plugin.py` | 无 | 写 | 无 | 单次 | 写入外部 Hermes 配置，可能替换指定 profile，仅限项目内写入时禁用 |
| `scripts/encoding/install.ps1` | 无 | 写 | 无 | 单次 | 修改 Windows 用户 PowerShell 配置及环境变量，仅限项目内写入时禁用 |
| `scripts/encoding/profile.ps1` | 无 | 无 | 无 | 辅助 | PowerShell 会话编码和命令配置 |
| `scripts/ci_local.sh` | 副本 | 写 | 无 | 单次 | 编译后执行根收集、导入顺序、根及逐包回归，依赖测试隔离 |
| `scripts/check_skill_artifacts.py` | 无 | 写 | 无 | 单次 | 在临时目录构建技能包、核对字节和摘要 |
| `scripts/testing/check_silent_exception_swallows.py` | 无 | 无 | 无 | 单次 | 静态扫描异常吞没点 |
| `scripts/check_factory_architecture.py` | 无 | 无 | 无 | 单次 | 用模拟 provider 检查工厂运行接口 |
| `scripts/skill_coverage_audit.py` | 无 | 无 | 无 | 单次 | 核对技能目录和覆盖情况 |
| `scripts/security/refresh_advisory_ledger.py` | 无 | 写 | 外部 | 单次 | 访问 OSV 并更新离线依赖公告台账 |
| `scripts/diagnostics/check_script_inventory.py` | 无 | 无 | 无 | 单次 | 离线检查本表路径、分类和重复项 |
| `scripts/code_graph/build_aiask_code_graph.py` | 无 | 写 | 可能联网 | 单次 | 可用 --graph 离线整理，否则 uvx 可能下载 Graphify。--clean 可删除指定运行目录，保留显式提供的语料 |
| `scripts/code_graph/build_aiask_graphify_corpus.py` | 无 | 写 | 无 | 单次 | 复制选定源文件生成语料，--clean 可移除旧语料目录 |
| `scripts/code_graph/check_endpoint_drift.py` | 无 | 无 | 无 | 单次 | 从已有清单和例外表核对端点差异 |
| `scripts/code_graph/curate_aiask_graph.py` | 无 | 写 | 无 | 单次 | 整理图谱并写分类摘要 |
| `scripts/code_graph/export_live_routes.py` | 初始化 | 写 | 无 | 单次 | 在进程内装配 Agent 路由并写清单，不向在线 Agent 发请求 |
| `scripts/code_graph/run_graphify_ast.py` | 无 | 写 | 无 | 单次 | 运行 Graphify AST 分析，将结果和缓存写入输出目录 |
| `packages/akshare-mcp/scripts/export_tool_registry.py` | 无 | 无 | 无 | 单次 | 输出当前 MCP 注册清单、签名与分类计数的 JSON |
| `packages/akshare-mcp/scripts/generate_tool_description_audit.py` | 无 | 写 | 无 | 单次 | 提取工具说明并写 Markdown 审计 |
| `scripts/organize_tdx_quant_docs.mjs` | 无 | 写 | 外部 | 单次 | 联网读取官方页面，归档源文件并重建项目下的 TDX 分类目录 |

## 数据初始化、同步与维护

| 相对仓库路径 | 数据库 | 文件 | 网络 | 运行方式 | 操作说明 |
|---|---|---|---|---|---|
| `scripts/_db_sync_common.py` | 只读 | 无 | 可能联网 | 辅助 | 选择市场标的，查询 SQLite 或请求行情源 |
| `scripts/data/sync/_db_sync_tasks.py` | 写入 | 可写 | 可能联网 | 辅助 | 由统一同步入口调用，获取数据并落库 |
| `scripts/ops/maintenance/db_init.py` | 初始化 | 写 | 无 | 单次 | 初始化主库、工厂表和独立任务板，检查成功后输出位置 |
| `scripts/db_init.py` | 初始化 | 写 | 无 | 单次 | 兼容命令，转发到 `scripts/ops/maintenance/db_init.py` |
| `packages/akshare-mcp/scripts/init_db.py` | 初始化 | 无 | 无 | 单次 | 初始化 AKShare 使用的 SQLite 结构 |
| `packages/akshare-mcp/scripts/archive/verify_fix.py` | 初始化 | 无 | 无 | 归档 | 旧修复核验，初始化后查表数 |
| `packages/akshare-mcp/scripts/check_db_status.py` | 初始化 | 无 | 无 | 单次 | 初始化后输出数据库和表计数 |
| `packages/akshare-mcp/scripts/verify_db_connection.py` | 初始化 | 无 | 无 | 单次 | 初始化后验证 SQLite 连通性 |
| `packages/akshare-mcp/scripts/audit_data_quality.py` | 只读 | 写 | 无 | 单次 | 按同一个快照统计各表，默认写到运行目录 reports/data_quality_report.json |
| `packages/akshare-mcp/scripts/backup_db.py` | 只读 | 写 | 无 | 单次 | 导出表为 JSONL，默认写到运行目录 backups/tables，不涵盖数据库结构 |
| `scripts/data/sync/db_sync.py` | 写入 | 可写 | 可能联网 | 单次 | 统一同步入口，按来源和任务写库，状态查询也要检查连接路径 |
| `scripts/db_sync.py` | 写入 | 可写 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/data/sync/db_sync.py` |
| `scripts/data/sync/db_sync_tdx.py` | 写入 | 可写 | 可能联网 | 单次 | 旧 TDX 参数转给 db_sync.py |
| `scripts/db_sync_tdx.py` | 写入 | 可写 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/data/sync/db_sync_tdx.py` |
| `scripts/data/sync/run_tdx_sync.py` | 写入 | 可写 | 可能联网 | 单次 | 运行 TDX 批量同步，写入所选库 |
| `scripts/run_tdx_sync.py` | 写入 | 可写 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/data/sync/run_tdx_sync.py` |
| `scripts/tdx_probe/run_tdx_sync_one.py` | 写入 | 可写 | 可能联网 | 单次 | 运行一个 TDX 同步任务 |
| `scripts/data/sync/audit_sync_core_market_data.py` | 写入 | 无 | 可能联网 | 单次 | 转发至 akshare_mcp.cli.audit_sync_core_market_data，刷新核心行情，--full 放宽预热限制 |
| `scripts/audit_sync_core_market_data.py` | 写入 | 无 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/data/sync/audit_sync_core_market_data.py` |
| `scripts/data/sync/audit_sync_factor_context_data.py` | 写入 | 无 | 可能联网 | 单次 | 转发至 akshare_mcp.cli.audit_sync_factor_context_data，刷新新闻、公告、研报与资金流 |
| `scripts/audit_sync_factor_context_data.py` | 写入 | 无 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/data/sync/audit_sync_factor_context_data.py` |
| `scripts/data/sync/free_data_daily_sync.py` | 写入 | 写 | 可能联网 | 单次 | 转发至 akshare_mcp.cli.free_data_daily_sync，日线、行业、资金与因子同步 |
| `scripts/free_data_daily_sync.py` | 写入 | 写 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/data/sync/free_data_daily_sync.py` |
| `scripts/data/sync/sync_market_fundamentals.py` | 写入 | 无 | 外部 | 单次 | 获取市场基础数据，--apply 才落业务数据 |
| `scripts/sync_market_fundamentals.py` | 写入 | 无 | 外部 | 单次 | 兼容命令，转发到 `scripts/data/sync/sync_market_fundamentals.py` |
| `scripts/data/sync/sync_market_universe.py` | 写入 | 可写 | 外部 | 单次 | 获取股票池及可选行业，--apply 才落业务数据 |
| `scripts/sync_market_universe.py` | 写入 | 可写 | 外部 | 单次 | 兼容命令，转发到 `scripts/data/sync/sync_market_universe.py` |
| `scripts/data/backfill/backfill_classic_factor_ic.py` | 写入 | 无 | 无 | 单次 | 从已有因子记录回填经典因子 IC |
| `scripts/backfill_classic_factor_ic.py` | 写入 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/data/backfill/backfill_classic_factor_ic.py` |
| `scripts/data/backfill/backfill_hitrate_stuck_outcomes.py` | 写入 | 无 | 无 | 单次 | 回填卡住的预测结果，--dry-run 只作分类预览 |
| `scripts/backfill_hitrate_stuck_outcomes.py` | 写入 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/data/backfill/backfill_hitrate_stuck_outcomes.py` |
| `scripts/data/backfill/backfill_north_fund_em.py` | 写入 | 无 | 外部 | 单次 | 请求东财并回填北向资金 |
| `scripts/backfill_north_fund_em.py` | 写入 | 无 | 外部 | 单次 | 兼容命令，转发到 `scripts/data/backfill/backfill_north_fund_em.py` |
| `scripts/data/backfill/backfill_p0_data.py` | 写入 | 可写 | 可能联网 | 单次 | 多项数据和向量回填，可用 --report-path 写报告 |
| `scripts/backfill_p0_data.py` | 写入 | 可写 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/data/backfill/backfill_p0_data.py` |
| `scripts/data/backfill/backfill_stock_basic_metrics.py` | 写入 | 无 | 无 | 单次 | 用 stock_quotes 更新 stocks 基础指标 |
| `scripts/backfill_stock_basic_metrics.py` | 写入 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/data/backfill/backfill_stock_basic_metrics.py` |
| `scripts/data/backfill/backfill_stock_profiles.py` | 写入 | 可写 | 可能联网 | 单次 | 回填股票画像向量，--dry-run 仍有初始化 |
| `scripts/backfill_stock_profiles.py` | 写入 | 可写 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/data/backfill/backfill_stock_profiles.py` |
| `packages/akshare-mcp/scripts/remediate_market_doc_embedding_dimensions.py` | 写入 | 无 | 可能联网 | 单次 | 修正向量维度并重新嵌入，可调用嵌入服务 |
| `scripts/ops/run_forward_backfill.py` | 写入 | 无 | 无 | 单次 | 手动回填前向收益 |
| `scripts/ops/run_p0_1_data_freshness.py` | 写入 | 无 | 可能联网 | 单次 | 触发数据刷新并校验新鲜度 |
| `scripts/ops/maintenance/seed_strategy_factory_theme_graph.py` | 写入 | 无 | 无 | 单次 | 写入主题图种子记录 |
| `packages/akshare-mcp/scripts/run_sql_script.py` | 写入 | 无 | 无 | 单次 | 对选定库执行传入 SQL，按可变更任意表处理 |
| `packages/aiask-quant-core/scripts/compact_strategy_factory_json.py` | 写入 | 写 | 无 | 单次 | 默认预览，--apply 生成压缩副本，可另行替换源库或清理备份 |
| `packages/akshare-mcp/scripts/compact_strategy_factory_json.py` | 写入 | 写 | 无 | 单次 | 转发至 quant-core 同名压缩器，含替换与清理选项 |
| `scripts/ops/db_retention.py` | 写入 | 写 | 无 | 单次 | 默认预览，--apply 备份并删除超期记录，可做空间回收 |
| `scripts/ops/purge_weekend_snapshot_rows.py` | 写入 | 写 | 无 | 单次 | 默认查周末快照，--apply 备份并删除对应记录 |
| `scripts/legacy/runbooks/runbook_catch_up_2026_10_26.sh` | 写入 | 写 | 外部 | 归档 | 历史补数步骤，含联网同步、删除、回填，不可作为日常检查 |
| `packages/akshare-mcp/scripts/archive/_fix_schema.py` | 写入 | 无 | 无 | 归档 | 旧股票列修复，包含结构变更 |
| `packages/akshare-mcp/scripts/archive/fix_database_schema.sql` | 写入 | 无 | 无 | 归档 | 旧 DDL，含删除无代码的自选股记录 |
| `packages/akshare-mcp/scripts/archive/fix_existing_db.py` | 初始化 | 无 | 无 | 归档 | 旧入口调用当前初始化器 |
| `packages/akshare-mcp/scripts/archive/fix_stock_quotes.sql` | 写入 | 无 | 无 | 归档 | 旧行情表字段变更 SQL |
| `packages/akshare-mcp/scripts/archive/fix_watchlist_groups.py` | 写入 | 无 | 无 | 归档 | 旧自选分组修复，更新 watchlists 的 group_name |
| `packages/akshare-mcp/scripts/migrations/migrate_db_fix_columns.sql` | 写入 | 无 | 无 | 归档 | 旧列修复 SQL，需核对方言和历史版本 |
| `packages/akshare-mcp/scripts/migrations/migrate_db_schema.sql` | 写入 | 无 | 无 | 归档 | 旧行情和股票表 SQL，不能替代受版本管理的迁移 |
| `packages/akshare-mcp/scripts/__init__.py` | 无 | 无 | 无 | 辅助 | 包标记，无命令逻辑 |

## 行情、数据源与研究诊断

| 相对仓库路径 | 数据库 | 文件 | 网络 | 运行方式 | 操作说明 |
|---|---|---|---|---|---|
| `scripts/diagnostics/_readonly.py` | 只读 | 无 | 无 | 辅助 | 以只读 URI 和 query_only 打开已有库 |
| `scripts/diagnostics/_strategy_snapshot.py` | 只读 | 无 | 无 | 辅助 | 聚合策略通道、有效前向收益与契约字段覆盖率 |
| `scripts/diagnostics/monitor_position_aging.py` | 只读 | 无 | 无 | 单次 | 核对持仓年龄和缺失记录 |
| `scripts/diagnostics/monitor_signal_alignment.py` | 只读 | 无 | 无 | 单次 | 核对持仓策略的历史退出信号覆盖 |
| `tools/monitor_position_aging.py` | 只读 | 无 | 无 | 单次 | 转发至 scripts/diagnostics/monitor_position_aging.py |
| `tools/monitor_signal_alignment.py` | 只读 | 无 | 无 | 单次 | 转发至 scripts/diagnostics/monitor_signal_alignment.py |
| `scripts/monitoring/audit_gate3_statistical_metrics.py` | 只读 | 可写 | 无 | 单次 | 汇总 Gate 3 统计指标，可选输出审计文件 |
| `scripts/diagnostics/check_contract_fields.py` | 只读 | 无 | 无 | 单次 | 查询策略参数与契约字段 |
| `scripts/diagnostics/check_evidence.py` | 只读 | 无 | 无 | 单次 | 抽查策略信号证据 |
| `scripts/diagnostics/quick_check.py` | 只读 | 无 | 无 | 单次 | 统计实际记录的提交通道，预算轨道与账户阶段不算准入证据 |
| `scripts/diagnostics/verify_contracts.py` | 只读 | 无 | 无 | 单次 | 查看已存契约字段 |
| `scripts/check_contract_fields.py` | 只读 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/diagnostics/check_contract_fields.py` |
| `scripts/check_evidence.py` | 只读 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/diagnostics/check_evidence.py` |
| `scripts/quick_check.py` | 只读 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/diagnostics/quick_check.py` |
| `scripts/verify_contracts.py` | 只读 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/diagnostics/verify_contracts.py` |
| `packages/akshare-mcp/_verify_v2_fixes.py` | 只读 | 无 | 无 | 单次 | 旧 V2 检查，包含指数日线查询 |
| `scripts/testing/scenarios/check_data_service_channels.py` | 写入 | 写 | 可能联网 | 单次 | 按清单启动 stdio 子进程并调用厂商工具，可能连接本地客户端和外部服务 |
| `scripts/data/probes/check_data_source_channels.py` | 无 | 无 | 外部 | 单次 | 直接探测外部行情接口和口径 |
| `scripts/testing/scenarios/check_decision_layer_replay.py` | 初始化 | 无 | 可能联网 | 单次 | 调用买入决策做时点复现探测，可能访问行情源 |
| `scripts/data/probes/check_financials_agreement.py` | 只读 | 可写 | 外部 | 单次 | 用新浪指标核对库存财务数据 |
| `scripts/data/probes/check_kline_history_agreement.py` | 只读 | 可写 | 外部 | 单次 | 联网按市场抽样核对历史行情 |
| `scripts/diagnostics/check_trading_calendar_agreement.py` | 只读 | 无 | 无 | 单次 | 用指定窗口内的行情和融资数据核对日历，无样本时报告无法核实 |
| `scripts/diagnostics/check_factory_recovery.py` | 副本 | 写 | 无 | 单次 | 固定 SQLite 只读事务并核对备份与还原的结构和逐表摘要，临时副本在命令结束时清理 |
| `scripts/diagnostics/check_hitrate_evidence_gates.py` | 只读 | 无 | 无 | 单次 | 复核命中率证据，可显式指定 --db，仅打开已有库 |
| `scripts/diagnostics/check_paper_evidence_independence.py` | 只读 | 无 | 无 | 单次 | 分析纸上持仓与成交的相关性 |
| `scripts/diagnostics/check_paper_fill_integrity.py` | 只读 | 无 | 无 | 单次 | 比对成交价格、行情时点和日线范围 |
| `scripts/ops/maintenance/check_prediction_outcome_backlog.py` | 写入 | 无 | 无 | 单次 | 默认只读统计，--apply 写积压分类 |
| `scripts/diagnostics/check_quality_report_provenance.py` | 只读 | 无 | 无 | 单次 | 按报告生成时间核对指标来源 |
| `scripts/diagnostics/check_score85_progress.py` | 只读 | 无 | 无 | 单次 | 复算目标跟踪计数 |
| `scripts/diagnostics/probe_event_driven_data_readiness.py` | 只读 | 无 | 无 | 单次 | 查看事件数据表及覆盖度 |
| `scripts/testing/scenarios/probe_real_adapter_init.py` | 副本 | 写 | 无 | 单次 | 在临时 SQLite 运行真实适配器初始化 |
| `scripts/testing/scenarios/run_matrix_planner_dryrun.py` | 初始化 | 无 | 无 | 单次 | 使用运行库初始化适配器并运行矩阵规划 |
| `scripts/run_matrix_planner_dryrun.py` | 初始化 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/testing/scenarios/run_matrix_planner_dryrun.py` |
| `scripts/testing/scenarios/run_theme_regression_backtest.py` | 初始化 | 无 | 无 | 单次 | 读取历史数据执行主题回归回测 |
| `scripts/run_theme_regression_backtest.py` | 初始化 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/testing/scenarios/run_theme_regression_backtest.py` |
| `packages/strategy-factory/scripts/run_sc_calendar_research.py` | 无 | 写 | 可能联网 | 单次 | 读取本地期货数据并写结果，--online-generalization 可联网 |
| `packages/akshare-mcp/scripts/scan_tushare_permissions.py` | 无 | 写 | 外部 | 单次 | 调用 Tushare 探测权限并保存报告 |
| `packages/akshare-mcp/scripts/scan_tushare_proxy_support.py` | 无 | 写 | 外部 | 单次 | 探测 Tushare 代理，默认白名单位于运行目录 config/tushare_proxy_whitelist.json |
| `scripts/tdx_probe/probe_datasources.py` | 无 | 写 | 外部 | 单次 | 探测多家外部数据源并写结果 |
| `scripts/tdx_probe/probe_shapes.py` | 无 | 可写 | 可能联网 | 单次 | 调用本地 TDX 客户端检查返回结构，可能联网及写客户端缓存 |
| `scripts/tdx_probe/probe_tdx_all.py` | 无 | 写 | 可能联网 | 单次 | 批量调用本地 TDX 接口并写日志与结果 |
| `scripts/tdx_probe/probe_tdx_data_gaps.py` | 无 | 写 | 可能联网 | 单次 | 对 TDX 数据缺口做探测并写报告 |
| `scripts/tdx_probe/probe_tdx_data_quality.py` | 无 | 写 | 可能联网 | 单次 | TDX 质量探针会下载文件并写报告 |
| `scripts/tdx_probe/probe_tdx_deep.py` | 无 | 写 | 可能联网 | 单次 | TDX 字段探测并写结果 |
| `scripts/tdx_probe/probe_tdx_docs_full.py` | 无 | 写 | 可能联网 | 单次 | 按文档调用 TDX 客户端，写报告和结果 |

## 工厂治理、观测与回放

| 相对仓库路径 | 数据库 | 文件 | 网络 | 运行方式 | 操作说明 |
|---|---|---|---|---|---|
| `scripts/diagnostics/factories/analyze_high_skill_strategies.py` | 只读 | 无 | 无 | 单次 | 查询高技能评分策略 |
| `scripts/ops/factories/backfill_contracts_loop.py` | 写入 | 可写 | 无 | 循环 | 批量循环更新语义契约，直到任务完成 |
| `scripts/ops/factories/backfill_contracts_standalone.py` | 写入 | 可写 | 无 | 单次 | 单批更新语义契约 |
| `scripts/ops/factories/backfill_semantic_contracts.py` | 写入 | 可写 | 无 | 单次 | 生成并回写观察策略契约 |
| `scripts/diagnostics/factories/check_evidence_chain_completeness.py` | 只读 | 无 | 无 | 单次 | 抽样核对信号、订单、成交、持仓、收益和审计证据 |
| `scripts/diagnostics/factories/check_execution_universe_consistency.py` | 只读 | 无 | 无 | 单次 | 同一快照比较信号跟踪和孵化入口选取的策略及账户绑定 |
| `scripts/diagnostics/factories/check_formal_count.py` | 只读 | 无 | 无 | 单次 | 统计已记录通道，优先采用 params.submission_lane，兼容旧列 |
| `scripts/diagnostics/factories/check_four_factories_readiness.py` | 只读 | 无 | 无 | 单次 | 核对结构、会话锁、数据概况和命令文件，退出 0 仅表示静态检查完成 |
| `scripts/factories/check_four_factories_readiness.py` | 只读 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/diagnostics/factories/check_four_factories_readiness.py` |
| `scripts/diagnostics/factories/check_lifecycle_ledger_consistency.py` | 只读 | 无 | 无 | 单次 | 比较生命周期台账与数据库汇总 |
| `scripts/diagnostics/factories/check_p0_fixes.py` | 无 | 无 | 无 | 单次 | 检查补偿开关等行为 |
| `scripts/testing/scenarios/check_p1_integration.py` | 初始化 | 写 | 无 | 单次 | 使用项目内临时样例库验证跟踪入口和台账诊断，自动清理样例 |
| `scripts/testing/scenarios/check_p2_contract_unification.py` | 初始化 | 写 | 无 | 单次 | 使用项目内临时样例库验证公开契约、过滤和账户绑定，自动清理样例 |
| `scripts/diagnostics/factories/check_phase3f_results.py` | 只读 | 无 | 无 | 单次 | 查询历史质量门槛结果 |
| `scripts/diagnostics/factories/check_quality_fields.py` | 只读 | 无 | 无 | 单次 | 查看质量字段 |
| `scripts/diagnostics/factories/check_quality_session_lifecycle_integration.py` | 只读 | 无 | 无 | 单次 | 检查质量会话与生命周期衔接 |
| `scripts/monitoring/check_strategy_holdout.py` | 只读 | 写 | 无 | 单次 | 读取封存记录，生成证据文件，可显式 --replay |
| `scripts/factories/check_strategy_holdout.py` | 只读 | 写 | 无 | 单次 | 兼容命令，转发到 `scripts/monitoring/check_strategy_holdout.py` |
| `scripts/factories/probe_oos_load.py` | 写入 | 写 | 无 | 单次 | 仅在临时 SQLite 库生成合成行情，连续回放三批各 100 个候选，输出 JSON 性能记录，禁止计入业务验收 |
| `scripts/monitoring/check_strategy_quality_batch.py` | 只读 | 可写 | 无 | 单次 | 查询指定批次，可独占创建报告文件 |
| `scripts/diagnostics/factories/daily_check.py` | 只读 | 无 | 无 | 单次 | 汇总每日关键指标 |
| `scripts/diagnostics/factories/dashboard_full_monitor.py` | 只读 | 无 | 无 | 单次 | 输出一次工厂仪表板 |
| `scripts/monitoring/diagnose_factory_health.py` | 只读 | 可写 | 本机 | 单次 | 查库、进程并访问 127.0.0.1:8765/health，可用 --output 保存报告 |
| `scripts/factories/diagnose_factory_health.py` | 只读 | 可写 | 本机 | 单次 | 兼容命令，转发到 `scripts/monitoring/diagnose_factory_health.py` |
| `scripts/ops/factories/diagnose_formal_blockers.py` | 初始化 | 无 | 无 | 单次 | 初始化后排查正式孵化阻塞 |
| `scripts/diagnostics/factories/diagnose_formal_simple.py` | 只读 | 无 | 无 | 单次 | 查看已记录通道和有效前向收益 |
| `scripts/diagnostics/factories/diagnose_paper_orders.py` | 只读 | 无 | 无 | 单次 | 查看模拟订单 |
| `scripts/diagnostics/factories/diagnose_quality_gate.py` | 只读 | 无 | 无 | 单次 | 查询质量门禁 |
| `scripts/diagnostics/factories/diagnose_signal_evidence.py` | 只读 | 无 | 无 | 单次 | 诊断信号证据 |
| `scripts/diagnostics/factories/diagnose_submitted_queue.py` | 只读 | 无 | 无 | 单次 | 检查提交队列 |
| `scripts/ops/factories/enable_exit_pathways.sh` | 无 | 无 | 无 | 辅助 | 修改当前 shell 的持仓关闭开关，影响后续工厂行为 |
| `scripts/ops/factories/enable_semantic_contracts.py` | 无 | 无 | 无 | 单次 | 打印契约配置并修改当前 Python 进程环境 |
| `scripts/diagnostics/factories/investigate_exit_signal_gap.py` | 只读 | 无 | 无 | 单次 | 在同一快照下比较卖出信号、订单和信号跟踪范围 |
| `scripts/ops/factories/migrate_schema_status_to_incubating.py` | 写入 | 写 | 无 | 单次 | 备份并修改孵化状态列 |
| `scripts/monitoring/monitor_factory_quality.py` | 只读 | 写 | 无 | 可常驻 | 只读轮询工厂库并写质量记录，可选 --once |
| `scripts/factories/monitor_factory_quality.py` | 只读 | 写 | 无 | 可常驻 | 兼容命令，转发到 `scripts/monitoring/monitor_factory_quality.py` |
| `scripts/monitoring/monitor_manual_run.py` | 只读 | 无 | 无 | 循环 | 循环查询手动运行进度 |
| `scripts/diagnostics/factories/monitor_quality_session.py` | 无 | 无 | 无 | 单次 | 读取状态、锁、轮次文件和日志 |
| `scripts/ops/factories/repair_incubation_warmup_pool.py` | 写入 | 可写 | 无 | 单次 | 默认只读，--execute 修改预热池，--backfill-audit 独立触发回填，--output 写报告 |
| `scripts/ops/factories/seal_strategy_holdout.py` | 写入 | 无 | 无 | 单次 | status 只读，freeze 写不可变封存记录 |
| `scripts/factories/seal_strategy_holdout.py` | 写入 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/ops/factories/seal_strategy_holdout.py` |
| `scripts/diagnostics/factories/verify_migration.py` | 只读 | 无 | 无 | 单次 | 查询迁移后的结构与状态 |
| `scripts/monitoring/monitor_strategy_factory_rounds.py` | 只读 | 写 | 无 | 常驻 | 轮询 SQLite 并写轮次报告 |
| `scripts/ops/db_soak.py` | 只读 | 可写 | 无 | 循环 | 在指定时间内轮询库增长，可选写 JSON |
| `scripts/ops/live_readiness_smoke.py` | 副本 | 写 | 可能联网 | 单次 | 本地临时 Agent 状态或访问指定 Agent 地址，检查健康与控制路径 |
| `scripts/ops/_shadow_common.py` | 副本 | 写 | 无 | 辅助 | 以只读方式打开源库，写影子副本与运行文件 |
| `scripts/ops/_shadow_snapshots.py` | 只读 | 无 | 可能联网 | 辅助 | 读取影子库和 Agent HTTP 快照 |
| `scripts/ops/trade_prediction_shadow_validation.py` | 副本 | 写 | 可能联网 | 循环 | 写影子库、调用子命令与 Agent、保存验证结果 |
| `scripts/ops/run_dev_v1_ops.py` | 写入 | 写 | 可能联网 | 循环 | 运行限时灰度任务并写日志，rollback 可覆盖环境文件或数据库 |
| `scripts/ops/maintenance/reclaim_stale_task_runs.py` | 写入 | 无 | 无 | 单次 | 默认只读报告，--apply 按任务名和超时阈值更新未结束记录 |
| `scripts/reclaim_stale_task_runs.py` | 写入 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/ops/maintenance/reclaim_stale_task_runs.py` |
| `scripts/testing/strategy-execution-audit-acceptance.py` | 无 | 无 | 无 | 单次 | 从已有 JSON 校验审计报告字段 |
| `scripts/strategy-execution-audit-acceptance.py` | 无 | 无 | 无 | 单次 | 兼容命令，转发到 `scripts/testing/strategy-execution-audit-acceptance.py` |
| `scripts/testing/scenarios/strategy-incubation-history-replay.py` | 写入 | 可写 | 可能联网 | 单次 | 默认收集回放对象，--execute 执行，可显式指定或覆盖影子库 |
| `scripts/strategy-incubation-history-replay.py` | 写入 | 可写 | 可能联网 | 单次 | 兼容命令，转发到 `scripts/testing/scenarios/strategy-incubation-history-replay.py` |
| `scripts/testing/verify_installed_delivery.py` | 副本 | 写 | 无 | 单次 | 在项目临时目录检查安装产物、七个 stdio 服务和独立运行体，使用临时库并向标准输出写 JSON |
| `scripts/testing/analyze_strategy_quality.py` | 初始化 | 无 | 无 | 单次 | 使用适配器分析策略质量和生命周期 |
| `scripts/testing/check_incubation_factory_50_rounds.py` | 初始化 | 写 | 可能联网 | 循环 | 连续 50 轮孵化 dry-run，准备运行环境并写报告 |
| `scripts/testing/run_factory_verification.py` | 写入 | 写 | 可能联网 | 单次 | 默认 dry-run，--execute 才执行可写孵化。完整报告写入项目运行目录 |

## 旧版灰度与验证

| 相对仓库路径 | 数据库 | 文件 | 网络 | 运行方式 | 操作说明 |
|---|---|---|---|---|---|
| `scripts/legacy/dev_v1_ops/gray/_gray_phase1_runner.py` | 写入 | 写 | 可能联网 | 归档 | 旧灰度一阶段，启动实验、查询结果并写日志 |
| `scripts/legacy/dev_v1_ops/gray/_gray_phase_full.py` | 写入 | 写 | 可能联网 | 归档 | 旧灰度全阶段，运行子进程、轮询并写日志 |
| `scripts/legacy/dev_v1_ops/gray/_run_incubation_factory.py` | 写入 | 可写 | 可能联网 | 归档 | 直接触发旧孵化工厂单轮 |
| `scripts/legacy/dev_v1_ops/gray/_test_density_cycle.py` | 写入 | 写 | 可能联网 | 归档 | 启动工厂验证产出密度，轮询并写日志 |
| `scripts/legacy/dev_v1_ops/query/_check_v5_pr1_in_db.py` | 只读 | 无 | 无 | 归档 | 查近期报告中的指标 |
| `scripts/legacy/dev_v1_ops/query/_query_incubation_status.py` | 只读 | 无 | 无 | 归档 | 查孵化状态 |
| `scripts/legacy/dev_v1_ops/query/_query_p0_baseline.py` | 只读 | 无 | 无 | 归档 | 查历史报告基线 |
| `scripts/legacy/dev_v1_ops/verify/_e2e_p0_p1_force.py` | 无 | 无 | 无 | 归档 | 复用 run_dev_v1_ops.py verify，以模拟查询验证观察和入池开关 |
| `scripts/legacy/dev_v1_ops/verify/_e2e_v5_pr1.py` | 无 | 无 | 无 | 归档 | 用示例输入验证完整质量门禁的多重检验字段 |
| `scripts/legacy/dev_v1_ops/verify/_verify_v5_pr1_isolated.py` | 无 | 无 | 无 | 归档 | 用固定样例检查多重检验指标计算和合并 |
