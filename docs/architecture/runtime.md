# 八包、宿主与运行边界

[返回文档导航](../README.md) · [依赖版本](../ops/dependencies.md) · [脚本影响清单](../ops/scripts.md)

## 包之间如何依赖

下表按根 [pyproject.toml](../../pyproject.toml) 的安装顺序排列。第三列只列同仓库直接依赖，使用第一列的目录简称。第四列是安装后生成的 11 个控制台入口。可选功能、外部数据源、运行时注入以及系统客户端需要另外准备。

| 包目录 | 发行名 | 直接依赖 | 控制台入口 |
|---|---|---|---|
| [aiask-quant-core](../../packages/aiask-quant-core/pyproject.toml) | `aiask-quant-core` | 无 | 无 |
| [strategy-factory](../../packages/strategy-factory/pyproject.toml) | `strategy-factory` | aiask-quant-core | `aiask-factories` |
| [akshare-mcp](../../packages/akshare-mcp/pyproject.toml) | `akshare-mcp` | aiask-quant-core、strategy-factory | `akshare-mcp` |
| [data-mcp](../../packages/data-mcp/pyproject.toml) | `aiask-data-mcp` | aiask-quant-core、strategy-factory、akshare-mcp | `aiask-data-mcp` |
| [finance-mcp-servers](../../packages/finance-mcp-servers/pyproject.toml) | `aiask-finance-mcp-servers` | 无 | `aiask-finance-tdx`、`aiask-finance-ths`、`aiask-finance-em`、`aiask-finance-qmt` |
| [aiask-skills](../../packages/aiask-skills/pyproject.toml) | `aiask-skills` | 无 | `aiask-skills` |
| [reference-host](../../packages/reference-host/pyproject.toml) | `aiask-agent-reference` | aiask-quant-core、strategy-factory、aiask-skills | `aiask-reference-host` |
| [agent](../../packages/agent/pyproject.toml) | `aiask-agent` | aiask-quant-core、akshare-mcp、strategy-factory、reference-host | `aiask`、`aiask-agent` |

- `aiask` 提供 Agent CLI，`aiask-agent` 启动 HTTP 服务。对模型暴露的能力经过 `agent_*` 门面，内部 manager 由适配层调用。金融 MCP 服务受各自客户端、凭据和写入授权约束。保留默认关闭的实盘开关。
- `akshare_mcp.server` 与 `strategy_factory.mcp_server` 是两个独立的 MCP 入口。`aiask-factories` 启动后者。连接 MCP、启动四工厂、启动伴随服务是三项独立操作。[stdio 配置示例](../../.claude/mcp-servers-recommended.json)使用源码兼容启动器，示例中的工具数不作为当前验收基准。
- [金融技能正文](../../skills/finance/)由 [Hatch 构建钩子](../../packages/aiask-skills/hatch_build.py)打包并记录摘要。安装后可用 `aiask-skills --json` 检查发现结果。[ReferenceHost](../../packages/reference-host/src/aiask_reference_host/host.py)由 reference-host 包维护，可独立引用。Agent 依赖该实现。

## 宿主如何绑定工厂

外部调用工厂只通过 `strategy_factory.api` 与 `strategy_factory.runtime`。内部契约归 [contracts](../../packages/strategy-factory/src/strategy_factory/contracts/)，公共类型从 API 导入。quant-core 不导入工厂或宿主。AKShare 的 [业务服务](../../packages/akshare-mcp/src/akshare_mcp/services/)负责计算、执行、数据同步和查询，工具层保留 MCP 注册、参数和结果封装。调度器直接使用服务。

1. 宿主构造 `RuntimeProviders`。可参考 [AKShare 装配](../../packages/akshare-mcp/src/akshare_mcp/adapters/strategy_factory_runtime.py) 的 `build_strategy_factory_providers()`。数据、因子池、执行、事件、向量、研究查询与生命周期能力作为依赖传入。
2. [公共运行 API](../../packages/strategy-factory/src/strategy_factory/api/runtime.py) 的 `compose_runtime(providers, ...)` 绑定数据库、适配器、时钟、取消检查和资源关闭回调，返回当前实例的 `RuntimeDependencies`。使用 `build_scheduler_runtime_kwargs(dependencies=...)` 交给调度器。传递已有实例时不要再同时传 `providers` 或 `db`。每个宿主分别装配，不能靠替换进程全局变量切换正在运行的任务。
3. 因子、孵化、市场事件与 SignalTracker 的构造器可显式接收 `providers`。只登记本实例拥有的清理回调，退出时等待调度器关闭或依赖对象的 `aclose()`。旧宿主可通过兼容注册入口提供默认值，装配时读取快照。行为示例见[双宿主隔离测试](../../packages/strategy-factory/tests/test_runtime_dependency_isolation.py)。
4. [默认引导](../../packages/strategy-factory/src/strategy_factory/runtime/default_bootstrap.py)支持环境变量 `AIASK_STRATEGY_FACTORY_RUNTIME_CONFIGURATOR`，格式为 `模块:函数`。显式指定无法加载的提供方应报错。独立模式可使用本地 SQLite，缺少行情、研究或执行能力时应保留失败、跳过或降级原因。看到 `standalone_no_data_provider` 时不能推断真实数据任务已完成，也不能据此认定数据库只读。

导入 `akshare_mcp.storage` 只提供存储接口。Agent 在 FastAPI 生命周期启动时或 `--legacy-http` 绑定端口前显式装配工厂。AKShare 服务和数据任务也在首次使用数据库前完成装配。直接嵌入服务时先调用 `akshare_mcp.runtime.configure_local_strategy_factory_runtime()`。只初始化数据库则使用[结构注册与完整审计](../ops/schema-audit.md)。

显式配置按参数、环境变量顺序选择。新宿主的提供方、[存储服务与清理回调](../../packages/aiask-quant-core/src/aiask_quant_core/storage/runtime_hooks.py)先在独立上下文中登记，必需项齐备后才更新默认绑定。切换回独立模式时，新适配器只使用宿主装配之外登记的存储服务。既有适配器保留创建时的快照，已登记的清理回调保留并去重。见[宿主切换与失败回归](../../packages/akshare-mcp/tests/test_storage_host_bootstrap.py)。

源码启动使用当前检出的 `scripts/project_runtime.sh`，禁止从一个工作树加载另一个工作树的路径。安装态清除源码 `PYTHONPATH`，即使 `AIASK_PROJECT_ROOT` 指向包含源码的资料根，已安装工厂的子进程也不切回源码。插件的同目录模块使用相对导入（如 `from .helper import run`）；SDK 从配置目录加载，不向业务进程长期插入搜索路径。

## 实现入口和职责

| 调用入口 | 内部实现与保留边界 |
|---|---|
| [LLM 服务](../../packages/akshare-mcp/src/akshare_mcp/services/strategy_llm/) | 配置与异常共用一个定义，策略和因子共用协议解析。请求重试、冷却、响应修复及业务校验按各自调用契约执行。 |
| [工作流注册](../../packages/akshare-mcp/src/akshare_mcp/tools/ai_workflows.py) | 绑定七个[工具实现](../../packages/akshare-mcp/src/akshare_mcp/tools/workflows/)。[策略生成](../../packages/akshare-mcp/src/akshare_mcp/services/strategy_generation/)分离请求、阶段、重放、选择和候选转换。 |
| [工厂周期](../../packages/strategy-factory/src/strategy_factory/application/cycle_runner.py) | [各阶段](../../packages/strategy-factory/src/strategy_factory/application/cycle/)依次处理预热和快照、研究与就绪、候选和评估、提交与淘汰、汇总与留证。取消与失败保留已完成阶段的证据。 |
| [候选生成](../../packages/strategy-factory/src/strategy_factory/domain/spawning/) | 区分事件与因子来源、配额补位、参数与汇总。随机抽取顺序影响可复现性。 |
| [量化回测](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/engine.py) | 校验输入后由 [single](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/single.py) 选择单标的回放或编译执行路径。[portfolio](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/portfolio.py) 依次处理组合共享资金、卖出、买入和估值。两个路径共用成交限制与成本模型，分别保持原有的估值和清算时点。 |
| [成交与核算](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/execution.py) | [simulation](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/simulation.py) 维护单标的逐日状态，[ledger](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/ledger.py) 记录往返交易。费用与滑点、基准、指标分别见 [costs](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/costs.py)、[benchmark](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/benchmark.py)、[metrics](../../packages/aiask-quant-core/src/aiask_quant_core/backtest/metrics.py)。 |
| [回测筛选](../../packages/strategy-factory/src/strategy_factory/application/backtest_filter.py) | 同目录的 backtest_targets、backtest_trades、backtest_portfolio、backtest_events 和 backtest_report 分别负责目标、成交、组合、事件与展示。[screening](../../packages/strategy-factory/src/strategy_factory/application/screening/) 负责分层、执行、决策和留证。 |
| [预算反馈](../../packages/strategy-factory/src/strategy_factory/application/_budget_feedback.py) | [budget](../../packages/strategy-factory/src/strategy_factory/application/budget/) 处理输入、作用范围、评分、控制与解析；显式池、事件和标的池沿用原优先级。 |
| [生命周期报告](../../packages/akshare-mcp/src/akshare_mcp/services/strategy_lifecycle_shared/reporting.py) | 指标、质量面板、近轮诊断、孵化阻塞和轮次契约分别计算；报告保留原字段和缺失值语义。 |
| [孵化](../../packages/akshare-mcp/src/akshare_mcp/services/incubation/__init__.py) | 服务协调账户绑定、信号、下单、强平和回放。orders 按日隔离订单状态，policy 判断冷却与退出条件，settlement 使用调用方账本，metrics 区分历史净值和当日估值。 |
| [Agent 工具目录](../../packages/agent/src/aiask_agent/tools/catalog.py) 与 [工具注册](../../packages/agent/src/aiask_agent/tool_registry.py) | 金融与通用目录分别维护。注册器按策略和可用能力绑定工具。执行、会话、作业与外部工具处理在 [tools](../../packages/agent/src/aiask_agent/tools/) 下。 |
| [已确认动作](../../packages/agent/src/aiask_agent/adapters/confirmed_actions.py) | 先检查目标和参数，再交给[对应执行器](../../packages/agent/src/aiask_agent/adapters/actions/)。共用[工具绑定器](../../packages/agent/src/aiask_agent/adapters/registered_tools.py)将本次调用绑定到正确的 MCP 工具。保留审批、预演、限额和脱敏。 |
| [Agent HTTP](../../packages/agent/src/aiask_agent/app/composition.py) 与 [备用服务](../../packages/agent/src/aiask_agent/fallback_server.py) | 两者使用同一资源装配入口。备用服务按请求绑定运行时，响应、请求策略、目录及历史查询分别维护，写操作仍走原鉴权与审计。金融管理路由为查询和意图创建传入带请求上下文的审计调用器。 |

**研究复现**　策略工厂和量化核心的源码路径及内容参与样本外执行标识。即使固定样本的计算结果相同，旧登记也不能改用新标识重放。保留原版本环境和源码；新研究按新版本登记。没有历史运行数据时不能据此恢复旧观察期或证明策略收益。

## 四个运行体和伴随服务

以下模块可通过所选解释器的 `-m` 入口调用。表内的单轮参数可能写入数据库、联网或使用付费模型。只需核对命令计划时，使用[快速开始](../../README.md)给出的 supervisor 预演。

| 职责 | 包内模块 | 运行方式 |
|---|---|---|
| 监管四个子进程 | `strategy_factory.cli.supervisor` | `--dry-run` 输出计划，正常运行负责并发监管与重启 |
| 策略研究和提交 | `strategy_factory.cli.run_strategy_factory` | `--once` 单轮，`--dry-run` 校验配置 |
| 因子挖掘 | `strategy_factory.cli.run_factor_mining_factory` | `--once` 单轮 |
| 孵化 | `strategy_factory.cli.run_incubation_factory` | 默认单轮，`--daemon` 常驻 |
| 市场事件摄取 | `strategy_factory.cli.run_market_event_ingest` | `--once` 单轮，`--no-network` 限制网络获取 |
| SignalTracker | `strategy_factory.cli.run_signal_tracker` | 默认常驻，`--once` 单轮 |
| 因子定时计算 | `akshare_mcp.cli.run_factor_scheduler` | 默认按日运行，`--once` 单轮 |
| 每日市场同步 | `akshare_mcp.cli.run_daily_market_sync` | 默认单轮，`--daemon` 常驻 |
| 质量验证会话 | `strategy_factory.cli.run_strategy_factory_quality_session` | 连续采集并输出报告，可能实际执行工厂任务 |

[运行体清单](../../packages/strategy-factory/src/strategy_factory/api/runner_commands.py)固定为策略、因子挖掘、孵化、市场事件摄取。主管入口为 `-m strategy_factory.cli.supervisor`。[伴随服务脚本](../../scripts/ops/run_sidecars.py)另管 SignalTracker、因子定时计算、每日市场同步与 Agent HTTP。避免在同一库上重复启动同一角色。`scripts/ops/factories/start_quality_session_24h.sh` 只启动质量会话和轮次监控。手动孵化用 `-m strategy_factory.cli.run_incubation_factory --manual-once`，与普通单轮、预演、守护模式分开。详见[入口迁移清单](../ops/entrypoint-migration.md)。

数据刷新入口还有 `akshare_mcp.cli.free_data_daily_sync`、`akshare_mcp.cli.audit_sync_core_market_data` 和 `akshare_mcp.cli.audit_sync_factor_context_data`。名称带 audit 的后两项也能刷新数据。只核对结构时选择下方的只读审计。

**判读结果**　先核实当前进程、最近心跳、任务时间和数据日期，再查看业务状态。Agent worker 通过[单轮结果文件](../../packages/strategy-factory/src/strategy_factory/api/runner_result.py)接收版本为 `aiask.factory_result.v1` 的结果。控制面的[运行结果契约](../../packages/strategy-factory/src/strategy_factory/contracts/run_envelope.py)单独定义 `success`、`partial`、`degraded`、`failed`、`blocked` 和 `skipped`。进程退出码、旧状态文件和日志尾部不能代替业务结果。观察状态不授予交易资格。

## SQLite 归属

| 领域 | 维护入口 | 责任 |
|---|---|---|
| 核心、市场、因子、纸上账本与向量基础存储 | [quant-core SQLite](../../packages/aiask-quant-core/src/aiask_quant_core/storage/sqlite/) | 连接、事务、版本化迁移、市场与向量结构、账本读写 |
| 工厂域 `strategy_runtime` | [schema 注册](../../packages/strategy-factory/src/strategy_factory/infrastructure/factory_schema.py) · [工厂 DDL](../../packages/strategy-factory/src/strategy_factory/infrastructure/factory_schema_ddl.py) · [工厂仓储](../../packages/strategy-factory/src/strategy_factory/infrastructure/storage/) | 策略、孵化、预测、信号、调度、任务和证据的结构与 SQL |
| 执行规则 | [AKShare 纸上执行](../../packages/akshare-mcp/src/akshare_mcp/services/execution/paper.py) | 价格、费用、可卖数量与风控判断，借用调用者的账本连接 |

各仓储可以共享同一个 SQLite 文件、连接和事务。结构归属的拆分不要求搬迁历史数据。独立 quant-core 可以只初始化自身领域，集成宿主通过工厂公共 API 注册工厂结构和仓储。市场库与 Agent 会话库分开管理，路径见[项目内存储](../ops/project-local-state.md)。

使用[只读审计](../ops/schema-audit.md)核对受支持的版本、校验值与结构对象。已执行的 SQL 保持原文，变更需增加迁移版本。遇到历史校验漂移时保留原库、事务日志与证据，在离线副本上调查。仅有命名空间登记、表数量相同或对象结构一致，都不足以证明业务数据已经迁移完成。
