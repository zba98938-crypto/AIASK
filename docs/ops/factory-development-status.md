# 四工厂开发进度与验收证据（2026-12-30）

当前工作区已推进到 P9 本地回归和 P10 隔离演练。最新数据及灾备结果见[离线恢复记录](#p9-离线恢复与当前数据覆盖2026-12-30)。P0 独立签收未关闭，依据[开发方案](../../策略工厂四工厂改造开发方案.md)第 14 节，P10 正式门禁为 blocked。基线 e9ee2cc，检查时 HEAD 为 6351b7c，测试包含未提交改动。以下记录不能作为部署版本证明。

## 按目标核对实现

|目标|当前可检查的代码和行为|还需证明|
|---|---|---|
|[策略](../../01-策略工厂目标与能力.md)|策略版本、OOS 冻结复评、可交易性证书、分片回执、批次重算|批准后的门槛、真实策略主记录回读、30 组独立复核和后续两批|
|[因子](../../02-因子挖掘工厂目标与能力.md)|可见前缀排名、跨编译器一致性、入池事务、效果包与反馈回执|完整历史成分、全试验分母及影子组合净增量|
|[孵化](../../03-孵化工厂目标与能力.md)|纸上账本、信号来源、前向独立样本、容量敏感性、暂停恢复|真实时点自然闭合、风险和资金对账、最终切回演练|
|[事件](../../04-市场事件摄取工厂目标与能力.md)|来源恢复、时点与范围、事件影响、证据绑定|真实来源覆盖分母、连续周期恢复和成本后增量|

## 工程证据与正式门禁

- P0 的基线复核记录仍为 blocked。34 项问题需要逐项核对负责人、备份和独立复核意见。P1、P2 已有工程复核包，均记录正式签收待办。见本地 artifacts/four-factory/P0/README.md 和 P1、P2 下的 phase-signoff/reviewer-signoff.md。
- P3 至 P7 有实现与专项测试。未核实所有 D/O 问题已按第 12 节逐项关闭。P8 有事件与因子双链纸上恢复及证据校验测试，隔离数据不计入业务组数。
- P9 本地 Python 3.12.16、3.13.15 各通过八包、根测试、独立诊断及正反导入顺序。各版本根测试 4846 通过、22 跳过，另有诊断 52 通过、两种顺序各 4 通过。八包与根测试有重合，不能累加。首次 3.13 测试混入旧安装包的失败报告保留，修正后采用每项最后完成的报告。两版新构建的安装包也单独验证了存储钩子。尚需核查跳过项、远端 CI、[实际服务基线](factory-service-baseline.md)及预算。
- P10 的批次复算只允许追加撤销，重新生成历史决定并核对归档明细。40 项测试包含修改决定并重算摘要、明细变动、删批、撤销回退及多次修订。归档一致性不能证明原始输入已获批准。正式合格组数未知。

本地矩阵索引位于 artifacts/four-factory/P9/runs/20261229T163041Z-matrix/increment-matrix.json。索引记录源报告文件名、SHA-256、解释器和测试计数。22 个作业按导入顺序拆分为 24 条记录。原始作业未绑定发布提交，不能据此签收生产版本。

## 下一次验收

1. 确认 P0 的责任分配、门槛、独立审批和撤销记录，按第 14 节补齐各阶段签收证据。
2. 在获批隔离环境固定新旧版本、同一只读输入与水位，逐业务键对账完整交易日及跨日周期。先完成停派、排空、切回和恢复复核。
3. 冻结独立评价窗口及候选全集，在影子纸上账户自然成熟后逐组核验。首批达到 30 组且签收后再依次验证两个不重叠的后续批次。

## 组合增量复算输入

冻结清单中 trading_days 是有序、唯一的交易日期，initial_capital 是两个组合相同的期初资金。portfolio.before 和 portfolio.after 分别按日期提供 gross_pnl、cost、invested 和 capacity，均以同一货币单位计量。net 为两组累计扣费损益之差，若传入声明值则核对一致性。缺日、负成本、超出现金或容量均阻断工程判定。旧归档缺少这些字段时应保留原件，并从原始输入重建新版本。当前计算仅适用于无外部出入金的多头组合，尚需独立核验风格暴露和真实成交。

## P10 双版本回放导出对账

先在离线目录中从同一冻结输入创建两个新副本。分别使用固定版本执行隔离回放，关闭写入连接后再导出。以下命令中的版本名是占位符，实际执行时替换为两个可追溯的版本。准备命令只复制数据库，版本名由调用者提供，工具无法证明对应版本确实运行过。

    python -m strategy_factory.cli.rehearse_factory frozen.db old new
    # 在两个副本上分别完成隔离运行，保留 old/rehearsal.json 和冻结的 workload.json
    python -m strategy_factory.cli.export_replay old/rehearsal.json workload.json old old-version old.json
    python -m strategy_factory.cli.export_replay old/rehearsal.json workload.json new new-version new.json
    python -m strategy_factory.cli.compare_replay old/rehearsal.json workload.json old.json new.json

导出文件必须是新路径。workload.days 是有序、唯一的交易日。每个 shards 元素提供 day、逻辑 key、old 和 new 两侧完整派发 ID、按顺序排列的 target_codes（1 至 40 个不重复代码）。历史模式另需 run_pairs，见下文。派发 ID 和运行 ID 分别配对。

每侧导出包含计划和工作负载摘要、records 及逐日 ledger_keys。比较时重新从各自 SQLite 只读事务读取 strategy_factory_dispatches、strategy_factory_runs、strategy_factory_run_artifacts、strategy_status_events 和 paper_trades，逐项比对分片、回执、候选、证书、状态和成交。两侧导出同时遗漏相同成交仍能查出。若原始库也同时缺失事实，仍需借助预登记计划或独立原件核验。accepted 表示分片回执已确认，业务准入始终关闭。

退出码 1 表示输入无效，2 表示有缺口或未解释差异，0 表示本次对账通过。独立复核差异后可追加 --explanations notes.json，按差异 ref 填写说明。说明不能消除缺失记录。成交按原表 id 核验，版本间随机 ID 差异需逐笔核对。

### P10 候选对象核验

build_candidate_artifact 保留前 12 条展示摘要，并将每个准备完成的候选标识和内容摘要写入 candidate_manifest。对账结果的 candidate_objects 按日期、运行号和候选标识逐一列出差异。仅含 candidate_briefs 的历史批次缺少完整明细，需要从原始候选重放；有完整 candidates 数组的旧载荷可以复算。重复标识、数量不符或证书在相同运行中找不到候选均阻断。此检查不证明证书已经通过交易门禁。

### P10 运行号配对

若两版运行号不同，在 workload 中加入 run_pairs 数组，每项形如 {"day":"2026-01-05","key":"batch","old":"run0","new":"other0"}。每侧运行号须唯一，每日逻辑键须唯一，覆盖两侧全部候选批次。导出和账本仍保留原始运行号。原值通过核验后才按逻辑键对齐批次、证书和候选对象。时间戳及载荷内的字段保持原样，差异仍需复核。未传映射时沿用原始键。映射变更后需重新生成 workload_hash 和差异说明。

### P10 上海日期归属

先转换到 Asia/Shanghai，再用 workload.days 筛选。带偏移量的时间戳按原偏移量解析。工厂产物和状态事件无时区的 created_at 按 SQLite CURRENT_TIMESTAMP 的 UTC 语义解析。无时区 trade_time 默认上海当地时间，若写入端存储 UTC，在 workload 指定 "fill_timezone":"UTC" 并重新生成两侧 workload_hash。两侧须使用相同的无时区成交时间约定。导出 value 保留未转换的原始时间字符串。此处确定上海自然日，交易所休市日及历史回放模拟日期需另行核实。

### P10 A 股连续交易日核验

workload.days 须覆盖首尾日期间全部 A 股开市日。使用项目交易日历 VERIFIED_YEARS（当前 2025 至 2027），拒绝未核验年份、节假日、调休周末及遗漏开市日。区间内休市日的纸上成交触发 off_schedule_fill，区间外记录不纳入本次对账。此规则不推断未申报的首尾日期，也不把历史回放执行时间自动替换为模拟日期。

### P10 历史执行日期与模拟交易日

workload.historical_replay 为 true 时，run_pairs 须覆盖每个模拟交易日。候选、证书通过 run_id，状态通过 metadata.factory_run_id，在日期过滤前归入对应模拟日。先核验原始时间与运行号，再按逻辑运行键比较。成交仍需要写入模拟 trade_time。模拟区间内无法关联的非成交记录会阻断。区间外缺少关联的状态不能自动识别为本次回放，仍需写入端保障运行号完整并核实派发范围。默认关闭此模式。

### P10 状态事件运行号写入

FactoryCycleRunner.run 在执行流水线时绑定当前任务的运行号。SQLite update_strategy_status 在状态变更事务内补齐 metadata.factory_run_id，拒绝冲突值。元数据压缩后若丢失运行号则尝试保留关联字段，仍超出预算时回滚。周期外的独立写入和跨进程任务仍需显式传递运行号。历史缺失数据不会被自动补写。

### P10 首次提交事件

StrategyUpsertService 从候选或策略参数取得 factory_run_id，借此支持没有本地周期上下文的提交。显式编号与当前周期冲突时在保存前拒绝。SQLite 在同一事务中为带运行号的新提交记录从 NULL 到初始状态的事件，重复保存已有策略不再创建初始事件。已有策略后续真实状态变化沿用 update_strategy_status。不会反推无运行号的历史记录。

### P10 独立进程提交与回读

测试 test_spawned_worker_replay 在两个顺序启动的 spawn 子进程中分别调用 register_factory_schema 后初始化 SQLiteAdapter，反序列化同一合成候选并调用 StrategyUpsertService 和 FactoryRepository。父进程按历史模拟日读取事件并核对唯一性。子进程不会继承父进程的测试注册，缺少初始化时实际复现 MissingCapability: save_strategy。状态更新先检查接口签名，内部 TypeError 不再触发无元数据重试。含 factory_run_id 的写入禁止降级为两参数调用。未覆盖生产派发队列、并发争抢或双版本业务验收。

### P10 双进程争抢与暂停回滚

两个独立 spawn 进程读取相同 queued 记录后同步领取，修复前在条件更新处复现 sqlite3.OperationalError: database is locked。带 expected_status 的派发更新现在先执行条件写入，再在同一事务中核验暂停标记，暂停则回滚。测试验证唯一获胜者、迟到失败无法覆盖完成状态、暂停后重新打开数据库整行不变。Python 3.12 和 3.13 各重复五轮。使用临时 SQLite 和真实 standalone 领取方法，完成状态由测试调用存储接口写入，未运行生产策略计算。

### P10 派发和运行回执的存储验证

在 4096 字节限制下，旧路径分别复现 KeyError 'runner' 和 KeyError 'missing_target_codes'。前者由派发诊断超限造成，后者由小摘要中的 quality_gate 触发 SQL 参数二次压缩造成。aiask_quant_core.factory_receipts 统一声明需要原样保留的字段。超限时允许压缩诊断，完整回执仍超限时抛出 factory_receipt_over_budget，拒绝覆盖已有记录。test_replay_from_runner.py 使用临时 SQLite 验证重开读回、超限拒写、1 和 40 个目标的独立派发与首次提交状态事件。周期输入是合成的，两个副本使用同一份工作区代码，不能证明双版本业务灰度或真实接收。

### P10 批次复核与 P9 回归

批次复核按上海市场交易日核对冻结清单及两套组合，首尾和中间开市日都不能共同遗漏。跨批次追踪候选版本、机制、家族及对象摘要。历史待核关联继续待核，代表缺样本时保留其顺位。纸上、前向、样本外、证书和状态回执跨候选或跨批次复用时记录 source_conflict。正常复评需使用独立回执。

复核目录为 artifacts/four-factory/P9/runs/recheck.M5QeUt/final.eJ9XHi。Python 3.12 初次根测试因环境未安装 akshare_mcp 导致五项仓库外命令失败。保留 deep312.json，对照离线安装本地包后的 verified312.json 和 3.13 的 acceptance.json。两版诊断见对应的 probes 结果。合成批次与本地测试仅证明工程行为，真实独立家族、批准的连续窗口、双版本灰度和签收仍需单独举证。

### P8 恢复证据和历史版本只读兼容性

从项目根目录用已装依赖的 Python 3.12 或 3.13 执行。需本地 Git 对象 e9ee2cc，输出目录须为新路径。

    python -B packages/akshare-mcp/tests/paper_evidence.py build ./new-fixture
    python -B packages/akshare-mcp/tests/paper_reader_compat.py ./new-fixture

第二条命令先复核归档，再复制事件与因子各自的待处理、已提交、恢复后和闭合四个快照。分别用方案基线 e9ee2cc 和当前工作区源码启动隔离解释器，检查只读模式、加载路径、快照前后摘要。账户、订单、成交、持仓和逐日净值均按完整行摘要与 SQL 原表比较，保留重复次数。test_reader_rejects_shared_omission 模拟接口少返回一笔成交。恢复检查另核分笔和状态事件，旧版谱系不展示分笔节点时仍需核对分笔原表。

本地报告位于 artifacts/four-factory/P10/runs/readback.EUdGP5 下的 deep312-readers.json 和 acceptance-readers.json。每版 8 个快照、40 次表级比对一致。该结果仅证明两版读方能读同一套合成账本。未运行旧版本写入、业务切回或生产灰度，业务计数为零。

### P10 成交关联差异

compare_replay 和 export_replay 在同一只读事务内按 paper_trades 实际列读取 strategy_id、source_order_id、signal_id、position_id。修复前单独更换其中任何一个字段均可复现误报一致。旧库无列和新库有列但为空分别保留，新增差异需重新说明。旧导出若遗漏数据库已有的关联列，会触发 paper_fill_mismatch，请保留原件后重新导出。运行 packages/strategy-factory/tests/test_compare_replay.py 可复核。仅核对两侧记录差异，两版共同的错误关联仍需通过 trace_paper 单库逐笔对账。

### P10 单库订单关联复核

导出与比较在同一只读快照内核对来源订单、账户、标的、方向、共有的策略、信号及持仓字段，累计窗口内分笔数量不得超过委托。完整成交表缺订单表或缺对应关联列会阻断。历史库可按已有列比较，报告 incomplete_trade_links 列出关联字段缺失或为空的成交。reconciled 只说明两版差异已核对，不能代替 trace_paper 对全部时段的资金、持仓及分笔凭证复核。

### P10 跨窗口分笔成交

同一只读事务内按窗口内的来源订单号回查期初以前的分笔，复核绑定并累计至窗口末。范围外记录不进入导出清单，上海时区末日次日零点起的成交不影响本次核对。test_order_quantity_across_replay_boundary 分别验证恰好成交、超出一股和未来成交隔离。历史累计依赖副本保留期初以前的成交明细，不能证明已裁剪的历史完整。

### P10 分笔凭证回读

完整关联列的账本在导出及比较时使用同一事务读取 strategy_trade_position_fills。按上海交易日独立筛选凭证，复用 audit_fills 逐笔核对，窗口内成交全部缺失时仍检查孤立凭证。旧库缺少成交关联列时保留历史比较能力。packages/akshare-mcp/tests/test_paper_evidence_bundle.py 的 test_replay_verifies_native_receipts 用新建的事件和因子两条合成链验证单日、跨日、缺凭证、金额异常、错挂成交和孤立凭证。

### P10 交易日历验收与安装复核

用 python scripts/diagnostics/check_trading_calendar_agreement.py --db /path/to/market.sqlite --from 2026-01-01 --to 2026-12-29 --json --strict 只读检查指定市场快照。仅有证据且逐日吻合时退出 0，缺库、无证据和日历冲突分别返回 market_database_unavailable、no_market_evidence、calendar_disagreement。普通 JSON 仍可用于读取差异报告。首次复核时默认库无法打开，后续市场快照复核见下文。启用 AIASK_RUN_CLEAN_INSTALL_E2E=1 后，Python 3.12 和 3.13 的 test_clean_install_e2e.py 各通过 10 项。根目录无 desktop 子树，未验证其依赖忽略规则。

### P0 责任分配与材料适用性复核

复核 20261228T042728Z-73359 冻结包时，责任表与矩阵覆盖 34 项，有效且匹配的三角色分配为 0 项。复核单 P0-05 明确声明本阶段无业务写入或迁移，前后结构、生产谱系和业务回滚四项在本阶段不适用。已核对复核单和问题矩阵的清单摘要，原包保持不变。后续阶段仍需分别提供适用证据，P0 仍为 blocked。

### P0 完整离线复跑更新

[20261229T204734Z-71753 复跑索引](../../artifacts/four-factory/P0/README.md)记录了与历史提交逐例匹配的 52 项诊断及 227 项关联回归。当前两组均通过，直接映射 34/34 项问题。保留原始冻结包。未提供受控责任名册，核查程序因分配未完成退出 1，签收状态仍为 blocked。

### P9 离线恢复与当前数据覆盖（2026-12-30）

工作区基于 6351b7c，包含未提交改动。新证据目录为 artifacts/four-factory/P9/runs/recovery.lCxGIvcn。恢复结果见 recovery-index.json 和逐库报告，脚本与测试摘要见 source-digests.json。

在隔离目录运行以下命令。输入为已有 SQLite 副本。每个关键表单独指定，空表或缺表时退出 2，读取失败或复核不一致时退出 1。未指定必需表时只检查备份和恢复的一致性。临时副本在检查结束时自动清理。

    python -B scripts/diagnostics/check_factory_recovery.py snapshot.db --require-populated paper_trades --require-populated strategy_trade_position_fills --require-populated strategy_status_events

脚本在只读事务中固定原库视图，分别读回备份和还原库，比较完整性、结构、版本和每张表逐行摘要。测试覆盖已提交但仍在 WAL 的记录、未提交写入、并发提交、两次复制时的明细与结构差异。

已核验市场快照的 155 张表，非空 22 张。日线关联 5,584 只股票，共 1,648,810 行，最新收盘为 2026-12-29。行业板块关系覆盖 5,584 只，stocks.industry 非空 2,901 只。财务和个股两融均为空，要求这两表有数据时检查按预期退出 2。2026-01-01 至 2026-12-29 的交易日历严格对照退出 0。首次脚本因临时目录内 WAL 辅助文件清理失败退出 1，独立重跑退出 0。原复核目录为 artifacts/four-factory/P9/runs/20261230T032654Z-market.DsIkHm。

首轮 P8 合成归档恢复中，15 份原件逐文件摘要一致。8 个数据库分别执行在线备份和独立恢复，其中 0 个同时有成交、分笔凭证与状态事件。该版本合成提交没有携带工厂运行号。保留原档供比较。

[第二轮恢复索引](../../artifacts/four-factory/P9/runs/recovery-lifecycle.dpsjFiq1/recovery-index.json)记录了事件和因子在提交时写入的工厂运行号及初始状态事件。状态通过策略存储接口同事务写入。两个 Python 环境分别对 8 份快照执行备份和独立恢复，逐库报告摘要一致。6 份含成交与分笔的快照均保留初始状态，另外 2 份待处理快照无成交但有初始状态。15 份原件与独立归档的摘要相等。新旧读方均通过复核，两个旧版证据包仍能读取。测试覆盖三份快照同时漏记状态事件、重新计算文件摘要后仍被识别。首次归档命令在收集退出状态时误用 zsh 保留变量，已利用原有读回结果独立复核并生成索引，无需重写原件。

以上演练没有产生业务验收组。真实业务水位、远端 CI、压力与恢复预算、独立审批和两次切回仍须另行核验。P0 未签收，P10 正式门禁保持 blocked。

### P4 挖掘样本与运行记录（2026-12-30）

本次[离线报告](../../artifacts/four-factory/P4/runs/universe.v7pJMw0i/scope.diMpFUFi/readback.log)基于项目内同步后的只读行情库。目录中的 sample.json 保留筛选规则、逐股行数与不同日期数、排除原因、分层抽样顺序及未选清单。digests.json 记录代码和证据摘要。样本分母为 5224，健康检查后剩 0，抽样选中 0。最低历史仍为 500 个不同日期，重复日期会单独拒绝。源表不可读时，全量分母未知，显式请求的证券仍逐项列出。

样本不足时跳过搜索，保留空试验族、股票范围与跳过原因，报告经过事务读回。异常运行也保留已经获取的范围。Python 3.12 与 3.13 专项回归分别通过 71 和 71 项。当前名录和数据库更新时间不能还原当时可见的股票范围及修订历史，selection_sha256 只绑定筛选依据。本次证据不支持外推全市场，也不计入业务验收组。

临时批量、每日同步和调度器覆盖参数的 IC 历史使用独立查询名。查询时将回执的 ic_history_names 对应值作为 factor_name，周期仍传 period。全量常规调度沿用内置因子名。带覆盖参数的同步运行使用隔离实例。旧表中已经覆盖的聚合值需要用原始数据重放。[写入与读回测试](../../artifacts/four-factory/P4/runs/ic-isolation.VLQI8Bah)覆盖三个入口，纠正测试路径后的双版本关联回归各通过 81 项。[调度降级与异步证据](../../artifacts/four-factory/P4/runs/scheduler-scope.lcPHxgvx)的最终双版本回归各通过 94 项。

[试验族登记](../../artifacts/four-factory/P4/runs/trials.2X9gZfT3)和[试验分母回读](../../artifacts/four-factory/P4/runs/trial-audit.61hmWJrS)的双版本专项回归分别各通过 125 和 166 项。试验登记区分结构搜索、快筛和严格验证事件。分母证据与当前成分数据的历史可见性分别核验。

[四股历史补采](../../artifacts/four-factory/P4/runs/history-backfill.u62q1O86/live-check.jsonl)使用新浪和腾讯，分别为四只股票从 300 条补到 639 条。写入演练副本并逐字段确认旧行情未变，成交金额未知值保留为空。专项 20 项通过。此次只验证四股补采，不能证明全市场达到 500 日，也不能恢复历史退出证券。

严格验证、稳健性和样本外验证共用按交易所日历对齐的到期收益。停牌、整日行情缺口、重复交易日期和未知交易日历均有独立的处理或诊断。因子验证历史使用新口径标识，旧历史需重新验证后再使用。[最终关联回归](../../artifacts/four-factory/P4/runs/session-validation.Mo2Zfwtp)在 Python 3.12 和 3.13 各通过 559 项。首次失败和对应修订日志保留。该回归使用隔离库，没有重放实际已入池因子。
