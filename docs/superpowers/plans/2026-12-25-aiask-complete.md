# AIASK 深度重构收尾 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal**　交付可独立验证、可回滚的八包重构，并在 PR 上完成双版本检查。

**Architecture**　保留业务入口与依赖方向。按业务职责提取实现，通过公开契约和固定样本验证，再在同一修订上执行发布检查。

**Tech Stack**　Python 3.12、3.13，pytest，SQLite，GitHub Actions。

**Spec**　[深度重构交付标准](../../development/refactor-targets.md)

## Global Constraints

保留八包边界、接口、行为、错误与取消语义。禁止实盘、联网业务请求、改动旧数据库和历史证据。新增模块和函数以 800 行和 120 行为上限，数值内核或无法安全拆分的例外单独说明。只用项目内的隔离运行目录。先用原实现验证行为样本，再运行能揭示缺口的负向用例，变更后执行专项和整包回归。禁止以删减有效断言或扩大跳过范围获得通过。每批单独提交。

### Task 1 工厂周期、候选生成、回测筛选

在 `packages/strategy-factory/src/strategy_factory/` 保留 `application/cycle_runner.py`、`domain/spawner.py` 和 `application/backtest_filter.py` 的调用接口。拆分 899 行的 `_run_stages`、2,807 行的生成器和 2,098 行的筛选模块。新代码按阶段与职责放入 `application/cycle/`、`domain/spawning/` 和 `application/screening/`。保证治理、研究、门禁、异常、取消、超时、随机数顺序、配额、事务及持久化语义。不得以动态执行代码、全局回填、文件整块改名或仅增加转发层完成。保持对其他包只暴露现有公共 API。

- [x] 在 `packages/strategy-factory/tests/` 添加合成输入的行为测试，验证遇到就绪拒绝不继续提交、失败不吞取消、配额与候选去重、筛选结果和审计。优先复用现有场景，通过独立导入及真实行为验证提取的边界。
- [x] 保留 `FactoryRunContext` 对阶段状态的所有权，显式传递依赖。拆分预热和快照、研究和就绪、生成筛选、提交淘汰、汇总留证，主流程只协调执行。按风险独立提交。
- [x] 生成器按事件、因子、补充配额、参数和报告拆开，筛选按执行、判定和证据拆开。检查所有修改模块的路径日志。保持业务版本登记算法，版本切换由整合步骤负责。
- [x] 先执行以下专项，再执行整包。记录测试变化和未能拆分的数值核心。

```sh
"$PY" -B -m pytest -q packages/strategy-factory/tests -k 'spawner or cycle or backtest_filter or stage_contract'
"$PY" -B -m pytest -q packages/strategy-factory/tests
```

### Task 2 AKShare 生成与孵化

- [x] 用旧行为验证 `packages/akshare-mcp/tests/test_incubation_order_pipeline.py` 的减仓优先、挂单冷却、失败隔离。补充对策略生成与阶段回退的独立边界测试。
- [x] 提取 `services/strategy_generation/` 的请求、快照、规范化、阶段、模板、回退、重放和原因逻辑。迁移 `services/strategy_stages.py` 与 `services/_strategy_generators_generate.py` 保持原有依赖注入与公共名称。
- [x] 将 `services/incubation.py` 的账户、证据、订单、结算和强平分离。保留 `StrategyIncubationService` 接口、待成交去重、幂等、历史重放和写入顺序。分批验证并提交。

```sh
"$PY" -B -m pytest -q packages/akshare-mcp/tests -k 'generator or strategy_stage or incubation'
"$PY" -B -m pytest -q packages/akshare-mcp/tests
```

### Task 3 Agent 的动作、工具和 HTTP 边界

在 `packages/agent/src/aiask_agent/` 内拆分 `adapters/confirmed_actions.py`，按金融、工厂、文件、浏览器、插件和其他操作组织 `adapters/actions/`。统一多处 `_CaptureMCP` 的注册与调用适配，保证各工具绑定和错误返回一致。将 `tool_registry.py` 及 `tools/catalog.py` 的注册、工具目录构建和执行职责拆开。分离需要治理的 HTTP 请求校验、运行时调用与响应构造，保留 175 个方法与路径组合及 OpenAPI、确认、控制、审计、资金和权限限制。不要改动代码图实现和本任务以外的包。

- [x] 在 `packages/agent/tests/` 增加可观察的行为测试，覆盖非法参数、未确认、资金或交易限制、异常传递与工具绑定。核对现有 HTTP、动作与工具测试。
- [x] 统一注册适配并提取领域动作，保留可测试的注入点和公开签名。分离目录、注册与 HTTP 请求边界。禁止绕过策略检查，禁止通过动态回填模块改变全局状态。
- [x] 逐项核对路由及公开结构，跑以下用例后按领域提交。不得实际调用券商、外部连接、账户、插件或真实浏览器。

```sh
"$PY" -B -m pytest -q packages/agent/tests -k 'intent or action or tool or http or financial or guard'
"$PY" -B -m pytest -q packages/agent/tests
```

### Task 4 量化回测

在 `packages/aiask-quant-core/src/aiask_quant_core/backtest/` 拆分 `engine.py` 和 `_engine_support.py`。分离 execution、portfolio、costs、metrics、benchmark、validation 领域；与已有组件复用。保持公开签名、交易日、下单时点、费用、滑点、仓位、涨跌停、拒绝原因、空输入、数值精度和调用方行为。不得引入对工厂、宿主或数据服务的反向依赖。

- [x] 在 `packages/aiask-quant-core/tests/` 用固定行情对比完整成交、现金、持仓、净值、基准与指标，含费用升高和资金不足。保存旧版输出，验证提取后结果一致。
- [x] 先提取校验、基准、指标、费用，再分离交易执行与组合循环。保留不可随意打断的数值循环并明确理由。既有版本登记算法不变，版本号由整合阶段调整。
- [x] 以下专项和整包验证通过后提交。

```sh
"$PY" -B -m pytest -q packages/aiask-quant-core/tests -k 'backtest or execution or portfolio'
"$PY" -B -m pytest -q packages/aiask-quant-core/tests
```

### Task 5 版本化代码图

- [x] 在 `packages/agent/tests/code_graph/` 加入过期版本、脏源码、缺图、覆盖缺失及正确图用例。审查工作树中三份脚本草稿。
- [x] 修改 `scripts/code_graph/build_aiask_code_graph.py`、`build_aiask_graphify_corpus.py`、`run_graphify_ast.py`、`curate_aiask_graph.py`，使用八包清单，生成含提交号、UTC 时间、源码状态的图。只在 `.aiask-local/evidence/code-graph/<revision>/` 发布可复核产物，保留历史图。调整 `packages/agent/src/aiask_agent/code_graph.py` 的默认选择和不可用响应。
- [x] 校验历史资料未被写入，在干净提交上执行生成、查询、端点差异和故障测试。

```sh
"$PY" -B -m pytest -q packages/agent/tests/code_graph
make code-graph PY="$PY"
```

### Task 6 文档、日志与持续检查

- [x] 用失败夹具验证循环、越界、规模、路径注入、退役命令、旧日志、重复配置与协议。将结构检查接入 `scripts/diagnostics/`、`docs/ops/scripts.md`、`Makefile`、`.github/workflows/tests.yml` 和根测试。
- [x] 修复 `skills/finance/` 的失效文件、测试和旧桌面开发说明。维护当前架构、开发、运维、研究及归档文档。替换源文件中静态路径行号，保留业务消息、参数和诊断字段。
- [x] 记录规模例外及理由，执行路径、边界、接口、打包检查和负例测试。

```sh
make check PY="$PY"
make test-order PY="$PY"
```

### Task 7 发布与验收

- [x] 保留老版源码、wheel、环境与登记，升级本次变更的研究包版本。
- [x] 在 `docs/development/` 记录验收方法、退出条件和回退步骤。

每次更改候选提交后重新核验。[离线验收与回退](../../development/refactor-acceptance.md)列出判定规则。以归档中的完整提交号和同一提交的 PR 检查记录为准。

- 依次收拢第二批和第三批，生成独立构建与验收证据。
- 同一候选在 Python 3.12 和 3.13 执行根回归、逐包、导入顺序、八包构建与干净安装。检查 CLI、MCP、HTTP、技能、启动预演、离线影子及失败报告、严格结构正反例、固定样本。
- 将验证日志与清单留在外层项目的 `.aiask-local/`。核对分支差异，推送独立分支，创建 PR 并跟进所有检查。保持主分支和生产环境不变。

```sh
make test-root PY="$PY"
make test PY="$PY"
git diff --check origin/main...HEAD
```
