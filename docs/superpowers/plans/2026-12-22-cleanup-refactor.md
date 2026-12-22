# AIASK 清理与结构重构实施计划

状态：执行中。基线：53fc4d9。执行分支：codex/cleanup-refactor。

Goal: 保留现有功能和外部接口，完成可安装交付、服务依赖方向、工厂协作者、存储及目录职责治理。

Architecture: 保留八包和单机单用户运行模型。MCP/HTTP/CLI 只做边界适配，核心用例由单一所有者提供；宿主显式装配 provider，SQLite 文件及现存数据结构保持兼容。

Tech Stack: Python 3.12/3.13、Conda、pip、Hatchling、FastAPI、MCP、SQLite、pytest。

Spec: docs/reviews/项目结构深度解析与重构评估-2026-12-22.md。用户另行确定：全部阶段实施；允许内部破坏性整理；保留全部 Agent 能力；保持外部 MCP/HTTP 和主要命令兼容。

## 后续范围更新

用户要求所有资料和数据只保留在项目文件夹内。运行库、Agent 状态、临时文件、测试工件、构建目录和验收环境统一位于项目的私有目录 `.aiask-local/` 下。后文“仓库外”验收指隔离于源码树的项目内临时目录，清空源码搜索路径。共享环境不再安装项目包或充当交付位置，现有解释器仅作为开发工具读取。已存在的其他独立工作副本不自动合并或删除。

## Global Constraints

- 开发使用显式 /opt/miniconda3/envs/aiask/bin/python；不创建项目 .venv，不用 uv run，不自动下载/安装运行依赖。
- 所有 pytest 前置 hermetic；运行库、HOME、环境文件和子进程均隔离；禁止连接真实券商、改生产开关、启动长期工厂或计费模型。
- 真实数据库、持仓、历史证据、备份、快照和用户文件不删除、不重算。数据库验证仅临时库。
- 所有现有能力保留；只改结构及确认缺陷，不改策略、统计和风险门槛；None/reason、真实零、研究/观察/孵化/交易资格语义保持。
- 跨包访问工厂只能通过 api/runtime；contracts 为公共 API 重导出的内层契约；quant-core 不反向依赖工厂或宿主。
- 允许同批更新内部调用和测试 patch 目标、删除内部兼容壳；外部 module entry、十一项 console scripts、MCP/HTTP 参数和结果保持。README/MCP manifest 引用的主要脚本继续可调用。
- 不设置文件行数或删除数量 KPI。保留有效行为测试，不用注释/源码字符串证明运行行为。
- 不 push/merge/publish。新文件和有效回归用例纳入版本管理；测试日志保存到临时运行工件并在交付摘要准确记载。

## Task 1: 隔离基线与执行台账

Deliverable: 隔离 worktree、spec、任务清单、每任务状态与测试证据。

- [ ] 复用新 worktree，复制原审查报告和证据；保护主树未跟踪材料。
- [ ] 完整根测试使用 -vv/--durations 定位慢点，设置全局有界超时并记录未完成项，不伪报绿；同时跑已知边界失败确认基线。
- [ ] 依赖/入口/模块源位置仅诊断，不在基线阶段修改共享环境。保存真实 runtime 文件指纹用于前后核对。
- [ ] 建立每批精确文件所有权和评审记录；并行任务只允许互不冲突的文件，集成由主代理负责。

## Task 2: 交付入口入包与启动一致性

Owner: strategy-factory owns factory/supervisor/quality runners; akshare-mcp owns data sync and factor scheduler; Agent owns Agent HTTP/combined host sidecars.

- [ ] 四工厂、SignalTracker、supervisor、quality session 的可交付实现移至 strategy_factory.cli；原 runtime 模块只负责进程内执行，不重复编排。
- [ ] 根 scripts/factories 受支持命令成为薄壳；run_three/run_all 都指向单一 supervisor，保留参数、锁 FD 继承、PID/heartbeat、取消/重启、退出码和日志语义。
- [ ] 工厂 CLI 与 worker 改为 python -m strategy_factory.cli.<runner>，不再 parents[N]/根 scripts 定位。工具调用的数据同步实现归服务，包内 CLI 提供 argparse。
- [ ] scripts/run_mcp_stdio 在切换解释器后重新执行 wrapper 自身，保持显式开发根注入与已安装模式区别，避免加载旧 editable 树；不自行安装依赖。
- [ ] 移除 factory runtime 的 uv 自动 bootstrap；复用显式解释器解析，缺依赖给可诊断错误并失败退出。
- [ ] 验证从仓库外调用 CLI、默认配置及 MCP initialize/list、正常关闭；fake providers 和临时库验证 once/daemon/max_cycles/取消，不启动真实常驻进程。

## Task 3: 服务依赖第一切片与全部反向边

Deliverable: AKShare services/adapters/integration 中不再导入 tools 业务实现，tools 保留 MCP handlers。

- [ ] 首先下沉 batch_compute_factors 到 services/factors/batch.py；明确 BatchFactorRequest/Result 或等价 typed 参数，计算不接收 ok/fail/MCP action/JSON，tool adapter 包装原 envelope。
- [ ] factor scalar、snapshot、style/definitions 迁入同领域模块；factor scheduler 直接调用服务，保持原日期、缺失计数、多周期 IC、截面中性化开关和部分持久化语义。
- [ ] 纸上成交/对账/风险/订单事件下沉 services/execution；scheduler、matching engine、incubation 和 tool 共享单一执行服务，事务入口、交易幂等键和风控不变。
- [ ] 新闻/财务/量化/诊断/合规中被 service 使用的查询与纯逻辑下沉相应 services；manager/catalog 常量归 provider_contracts。所有仓库内调用改 canonical owner。
- [ ] factor_mining quality_summary 的跨包内部 import 改稳定公共出口，边界测试转绿；用 AST 检查所有服务->工具反向边为零。
- [ ] 对每条实际业务迁移先增加或沿用行为断言；不把导入转成字符串/动态 hook 来绕过边界。

## Task 4: 存储迁移审计与不可变版本

Deliverable: 迁移漂移不会自动刷新 checksum，历史升级可验证。

- [ ] 已执行 SQL 不可原位修改；checksum 相同跳过，不同明确 SchemaMigrationDrift，不更新台账、不执行新 SQL。
- [ ] namespace checkpoint 只作来源记录，不当实际结构验收；source owner 更新与 migration SQL identity 分开处理。
- [ ] 兼容已有被刷新过 checksum 的库：只读 schema postconditions/fingerprint 对照所支持版本；无证据不能自动承认已应用。提供只读 audit 命令输出 blocking reasons，不自动修真实库。
- [ ] 新库/历史 fixture 库的五个 app_core SQL、market/vector/factory 表、索引/触发器按 schema owner 验证；单版本事务失败回滚，重复初始化幂等。
- [ ] 迁移列表和结构指纹保存为稳定输入，不通过放宽测试或自动 baseline 漂移使其通过。

## Task 5: 工厂契约与运行装配

Deliverable: 显式 RuntimeDependencies 对象代替业务深处的全局 lookup。

- [ ] 内层 Protocol/DTO/选项归 contracts，公共 api 保持受支持导出；api 不再被 infrastructure 反向用作内部装配入口。
- [ ] runtime composition 构建 typed dependencies，宿主 AKShare 在入口传入数据、因子、执行、研究/事件、向量、生命周期服务；不注入 quant_manager/_lifecycle_scan 等 tool 函数。
- [ ] 生产运行入口使用每实例依赖；legacy registry 仅在公共兼容入口转换一次，禁止新 application 代码访问全局 registry。
- [ ] standalone 明确缺能力仍 fail closed；同进程两个 fake runtime 互不污染。支持时钟/取消/close 注入，所有已拥有资源只关闭一次。

## Task 6: 提交/质量门禁与单轮执行

Deliverable: SubmissionCoordinator 无 submitter 私有回调；决策、写入和动作分离。

- [ ] contracts 定义 SubmissionContext/SubmissionDecision/SubmissionOutcome；复用现有字段与版本，不改变 wire envelope 或候选 hash。
- [ ] SubmissionAdmissionAuthority 继续是唯一准入裁决。submission/quality 专职评估，submission/persistence 专职候选/指标/预测/报告写入，submission/lifecycle 专职既有 refresh 和后续动作。
- [ ] Coordinator 显式接上述服务和 repository，执行 resolve -> persist -> lifecycle -> report；禁传整个 submitter 或动态获取其私有方法。
- [ ] _submit_one 的身份/上下文构建、验证/风险、门禁、记录分别提取为协作者；同步更新原 Submitter 公共入口，移除内部全量 globals 导出。
- [ ] FactoryCycleRunner 接 run context + dependencies，不持有整个 scheduler；保持原 stage 顺序、partial/failed/observe 状态与只读行为。

## Task 7: 调度、预算和孵化支持收敛

- [ ] scheduler 拆为 SchedulingPolicy、DispatchPlanner、TaskExecutor 与持久 cursor/预算状态；原 façade 保持 start/stop/run_once/dispatch 等公共行为，取消共享 self mixin。
- [ ] 预算/背压/轮转/并发/日历输入显式化，保持时区、调度窗口、超时预算和间隔以完成时间计算的现有行为。
- [ ] 孵化支持 provider 直接实现 IncubationRuntimeSupport，整合现有两种 adapter；保留单一 IncubationOrchestrator。
- [ ] 旧 runner 中仍使用的结算、持仓清理、预测与审计迁入相应服务；静态无调用的 _run_once_impl 经 canonical 路径和缺陷注入验证后删除。
- [ ] 验证取消、超时、部分写入未知、重试幂等、dry-run/read-only 和只生成一次信号，不把未知计数变零。

## Task 8: Repository 职责与共享连接

- [ ] quant-core 保留 SQLite 连接、参数/事务适配和无上层依赖的 market/factor/vector 基础存储；工厂 repository contracts 与 SQL 实现归 strategy-factory infrastructure。
- [ ] 拆 MarketReadRepository、FactoryRepository、PaperLedgerRepository、VectorRepository 能力；同 SQLite 文件、同 connection/transaction handle 可跨 repository 使用，禁止嵌套打开独立事务破坏原原子性。
- [ ] 工厂策略/孵化/预测/任务/dispatch/evidence 存储实现迁至工厂包；纸上账户/订单/成交/nav 归执行服务消费的 ledger repository，连接 driver 仍 quant-core。
- [ ] typed storage context 注入业务需要的证据与审计服务，替换存储深处全局 runtime hooks；底层连接不调用情绪/LLM/域门禁。
- [ ] 旧 aggregate adapter 如为外部受支持入口则仅显式委派；内部调用迁到窄 repository，quant-core 不 import 上层 owner。
- [ ] 工厂 DDL 已属工厂保持，不拆物理库、不搬历史数据。原 SQL/输出/事务语义用临时历史 fixture 差分验证。

## Task 9: Agent 全能力按域装配

- [ ] 保留现有 routes、gateway 和生命周期；将 67 字段装配体拆为 Auth/SessionRun/ModelResponse/FinanceResearch/FactoryControl/PluginGateway 依赖对象，每个 router 接自己所需对象。
- [ ] native_capabilities 拆到 capabilities 的领域 handler builder，terminal/browser/media/learning/homeassistant 全保留且保持原权限与可选依赖行为。
- [ ] sessions 下收敛 session_store、broker/memory/todo/audit 等相关模块；models 管理模型 client 与 response streaming，runtime 保留循环与任务取消，不因改名引入双模块身份。
- [ ] 新建 app composition 创建各域依赖，close 一次；原 aiask_agent.server、runtime.AgentRuntime 受支持导入保留明确重导出。
- [ ] endpoint drift 测试每次在临时路径导出当前 app 路由并比较 allowlist；不读两份已提交快照自证。

## Task 10: 技能与 ReferenceHost 单一实现

- [ ] skills/finance 是正文唯一源；Hatch 构建阶段生成 bundle 和SHA清单，wheel 与 sdist 均自包含全部资源。源码与打包安装 discover 返回一致 skill 名称/元数据。
- [ ] aiask-agent-reference owns ReferenceHost，新增 aiask-skills 依赖；Agent 正式依赖 reference package 并仅保留外部兼容导出。reference-host 不反向依赖 Agent。
- [ ] 默认 skill 路径由资源 API 获取；默认 factory MCP command 使用 python -m strategy_factory.mcp_server；project_root/skills_dir 仅显式覆盖开发用途。
- [ ] 两边有效行为/conformance 测试保留，更新 canonical 实现 patch 点；确认无第二份业务实现后删除复制代码。

## Task 11: 文件清理、依赖真相与部署资料

- [ ] 根 uv.lock 原字节归档 docs/archive/dependencies/uv-desktop-api-legacy-20261222.lock.txt，记录原SHA；根不留假锁。
- [ ] pyproject 是直接依赖权威，统一平台 constraints 与 build/test profiles；Mac arm64 Python3.13 及CI Linux Python3.12/3.13分别解析，不以污染环境freeze代替解析。
- [ ] efinance optional legacy pin与finance-server统一至现有server 0.5.8；保留默认extras选择和功能，移除重复手工 requirements 有效入口，必要导出生成。
- [ ] tools 两只读监控实现移 scripts/diagnostics，使用只读URI和runtime_paths；失效Windows监控launcher原字节归档。其余脚本按实际 read/write/network/daemon 分类，更新引用。
- [ ] monitoring 配置与 launchd 模板迁 deploy，旧文档只保导航；渲染明确python/project/runtime路径，模板不自动安装。
- [ ] docs/README 唯一总导航，当前/目标/历史分开；修正过期DAG/schema owner/sidecar和命令口径。保留历史报告原路径/正文，新的当前页链接历史而非改写成绩。
- [ ] strategy_spec file/package碰撞、全量globals导出、generator已确认复制、内部compat shim逐一收敛；未证明不可达的函数不因相似而删。

## Task 12: 产物、全仓与最终复核

- [ ] 项目私有 staging 构建8包 wheel 和skills sdist；一次性项目内Conda prefix安装，不改变共享aiask。离线安装验收用wheelhouse且记录SHA。
- [ ] 清除PYTHONPATH/项目根和业务env，在独立于源码的项目内 cwd 验8包来源、十一console entry、MCP initialize/list/close、资源；fake provider验证工厂CLI，不靠 --help 代替握手。
- [ ] 完成8包pytest和根pytest；如果新旧并存产生失败，修实现/测试patch目标，不能弱化断言。受影响链红绿验证、跨包边界、schema升级、只读未知语义均过门。
- [ ] 根compile/AST/文档链接和入口目录一致；真实runtime指纹不变；静态服务->工具边归零，未迁移边如客观存在明确列为未完成而非隐藏。
- [ ] 独立审查全部变更并修复重要问题；按任务提交，交付分支、可用产物与完整测试结果，不自动合并发布或部署真实服务。
- [ ] 交付环境仅安装在项目私有目录，保留原共享环境；若依赖或产物门禁未过，报告具体阻断。

## Task sequencing and review

Task1先行。Task2/10/11交付与Task3业务下沉、Task4迁移可以由严格独占文件的worker并行，接口集成由root串行。Task5依赖Task2/3；Task6/7依赖Task5；Task8依赖Task4/5；Task9独立于工厂具体实现但待稳定接口集成；Task12最后。所有冲突、测试范围与实际未完成项记进执行台账。
