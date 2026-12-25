# 七阶段重构的离线验收与回退

[原始基线](refactor-baseline.md) · [验收范围](refactor-targets.md) · [现行架构](../architecture/runtime.md) · [命令迁移表](../ops/entrypoint-migration.md)

## 先确定比较版本

| 批次 | 代码 | 要核对的变化 |
|---|---|---|
| 基线 | `20c852e` | 保存旧代码、约束、运行入口、响应契约与研究执行标识。 |
| 第一批 | `23c02d3` | 清理旧转发入口，统一启动、宿主装配和结构审计。外部调度者按迁移表换用新命令。 |
| 第二批 | `d5e8841` | 拆分策略生成、模拟孵化、金融工作流、工厂治理、周期与筛选。 |
| 第三批 | 待验分支的完整提交号 | 核对 Agent、回测、日志、版本化代码图和持续检查。PR 运行记录按提交核对，合并前再看目标分支的变动。 |

在干净检出上记录 `git rev-parse HEAD` 和 `git status --porcelain`。每批分别保留源码归档、八个 wheel、依赖约束、解释器版本、平台、研究标识和测试清单。旧版本要在原始环境复核。Git 归档可用于构建，代码图需要有 Git 元数据的检出。原项目的交付证据位于项目内私有目录，不随源码发布。

## 源码检查

使用[已准备好依赖的解释器](../ops/dependencies.md)。在仓库根目录运行。下面的命令在新的子 shell 内设置一次性目录，不会加载项目环境文件。安装和升级依赖只使用独立前缀。

```bash
(
  set -eu
  PY="${AIASK_FACTORY_PYTHON:-/opt/miniconda3/envs/aiask/bin/python}"
  export AIASK_FACTORY_PYTHON="$PY" AIASK_PROJECT_ROOT="$PWD"
  export AIASK_LOAD_PROJECT_ENV=0 AIASK_AGENT_LOAD_PROJECT_ENV=0
  export LIVE_TRADING_ENABLED=0 BROKER_ALLOW_WRITE=0 LIVE_TRADING_ALLOW_WRITE=0
  export PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1
  unset PYTEST_ADDOPTS AIASK_RUN_CLEAN_INSTALL_E2E AIASK_TEST_WHEELHOUSE
  unset AIASK_SQLITE_PATH AKSHARE_MCP_SQLITE_PATH STRATEGY_FACTORY_TASK_BOARD_PATH
  unset AIASK_AGENT_STATE_DB AIASK_AGENT_INTENT_DB AIASK_AGENT_QUANT_RESEARCH_DB
  . ./scripts/project_runtime.sh
  case_dir="$(mktemp -d "$TMPDIR/acceptance.XXXXXXXX")"
  export AIASK_RUNTIME_HOME="$case_dir/runtime" AIASK_AGENT_HOME="$case_dir/agent"
  export AIASK_SQLITE_PATH="$case_dir/market.sqlite3" AKSHARE_MCP_SQLITE_PATH="$case_dir/market.sqlite3"
  export STRATEGY_FACTORY_TASK_BOARD_PATH="$case_dir/board.sqlite3"
  . ./scripts/project_runtime.sh
  printf 'Acceptance directory %s\n' "$case_dir"
  make test-root PY="$PY"
  make test PY="$PY"
  "$PY" -B scripts/ops/live_readiness_smoke.py --self-test --pretty
  "$PY" -B -m strategy_factory.cli.supervisor --python "$PY" --dry-run
  "$PY" -B scripts/code_graph/export_live_routes.py --out "$case_dir/routes.json"
  "$PY" -B scripts/code_graph/check_endpoint_drift.py --live-routes "$case_dir/routes.json"
)
```

每个解释器单独执行。根测试包含结构检查、用例收集和两种导入顺序。八个包的独立测试与根测试覆盖同一组用例，分别记录。核对收集差异、跳过项、警告及失败原因。远端 Linux 两种 Python 各运行根任务及八个包的任务。macOS arm64 的 3.12 运行仅作补充。

## 逐项判定

| 范围 | 通过条件 |
|---|---|
| 版本和安装 | 从同一提交的全量源码归档构建八个 wheel。先装入各自独立的干净环境，再比对安装文件与 wheel，运行 `pip check` 及受支持目标的依赖检查。发行版升级不改变 HTTP 协议版本或客户端协商的 MCP 协议。 |
| [独立交付](../../scripts/testing/README.md) | 从源码目录外清除 `PYTHONPATH` 与源码根覆盖，使用安装环境独立验证 11 个命令、7 个 MCP 服务的初始化、分页枚举、入参结构和正常关闭。分别验证 4 个工厂运行体及独立的 SignalTracker。 |
| [技能构建](../../scripts/testing/check_skill_artifacts.py) | 对照 19 个技能的资源清单，直接 wheel、源码分发和从源码分发重建的 wheel 内容一致，修改过的源码分发应被拒绝。 |
| Agent 与[代码图](code-graph.md) | 175 个方法与路径组合、OpenAPI、工具目录、错误返回和请求审计与基线一致。代码图的提交号、源码状态、八包和命令覆盖正确。换版或修改源码后应报告当前图不可用。 |
| 策略与回测 | 固定行情、日期、时区、随机序列、配置与离线模型。逐项核对候选、拒绝、取消、交易顺序、成交、费用、现金、仓位、逐日净值和证据。运行耗时单列，业务差异需查明原因。 |
| [结构](../ops/schema-audit.md)与影子回归 | 对一次性空库执行初始化和严格审计。当前应有 411 项，应用 19、行情 166、工厂 171、向量 55。还要核对定义与指纹。删表、删索引夹具必须失败。影子基线在新副本上完成 4 条回归和孵化预演，故意缺解释器时应返回非零并保存 4 条错误，源库校验和不变。 |
| 启动计划 | 核对 Shell 生命周期测试、PowerShell 的三运行体和四运行体预演、非法时长拒绝及 launchd 渲染结果。仅检查计划，不加载服务或连接券商。 |

清洁安装专项的离线 wheel 目录必须位于项目内，内容须匹配当前平台并含构建工具。先设置 `AIASK_TEST_WHEELHOUSE`，再在已清除 `PYTEST_ADDOPTS` 的隔离环境启用 `AIASK_RUN_CLEAN_INSTALL_E2E=1` 运行[安装测试](../../packages/strategy-factory/tests/test_clean_install_e2e.py)。单列此组结果。构建、启动、负例、归档和远端 CI 任一环节未验收时，分别标明状态。

## 兼容性说明与回退

- 金融管理的 HTTP 查询和意图入口传入带请求上下文的调用器。直接使用底层辅助函数而省略调用器时，旧版会因缺少审计上下文参数失败。调用方应通过受控入口，不能绕过审计。
- 工厂原始记录中的复用标记与精简摘要的复用计数可能不同。复核时分别保留原始记录和摘要，不能据单个摘要字段重算历史证据。
- 出现回归时，按批次选择上一份通过验收的提交、同版本 wheel、约束和独立前缀，核对校验清单。先预演旧版本入口和调度计划，避免新旧任务同时运行。未切换生产环境时只需保留现用版本。
- 研究复现要采用[登记时的环境和输入](../research/README.md)。不要混装新旧 wheel、重写执行标识、删除证据或对业务库执行逆向迁移。合并、部署、真实服务切换及交易授权由维护者另行决定。
