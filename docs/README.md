# AIASK 文档导航

本仓库交付八个 Python 包，提供 Agent HTTP、MCP 服务、金融技能和研究工厂。仓库内没有桌面前端。下方按用途区分当前操作、设计目标和历史记录。运行某条命令前，先查看它会访问的数据库、网络和文件。

## 当前操作

| 想做什么 | 入口 |
|---|---|
| 第一次从源码检查项目 | [根目录快速开始](../README.md) · [开发规则](../CLAUDE.md) |
| 查八包依赖、入口和工厂职责 | [包、宿主与运行边界](architecture/runtime.md) · [金融软件服务](../packages/finance-mcp-servers/README.md) |
| 选解释器、安装包或复核版本 | [依赖清单、构建与测试配置](ops/dependencies.md) |
| 查测试目录、运行离线场景或验收 wheel | [测试与安装验收索引](../scripts/testing/README.md) |
| 复核七阶段改动或按批次回退 | [版本、离线验收与回退](development/refactor-acceptance.md) |
| 确认数据、临时目录和缓存位置 | [项目内存储](ops/project-local-state.md) |
| 理解结构检查和静态依赖 | [结构规则](development/structure-checks.md) · [当前提交代码图](development/code-graph.md) |
| 查读写范围、联网和进程生命周期 | [运维脚本清单与离线覆盖检查](ops/scripts.md) |
| 检查离线数据库副本 | [SQLite 结构与迁移审计](ops/schema-audit.md) · [持仓和信号监控](../scripts/diagnostics/README.md) |
| 审阅部署文件 | [launchd 渲染模板](../deploy/launchd/README.md) · [监控配置示例](../deploy/monitoring/README.md) |
| 了解研究标准、证据和版本复现 | [研究导航](research/README.md) |
| 了解数据口径与开发限制 | [数据源台账](DATA_SOURCES.md) · [交易资格标准](STRATEGY_TRADEABILITY_STANDARD.md) · [研究验证标准](RESEARCH_TRACK_SUCCESS_CRITERIA.md) |

**证据范围**　本页以源码入口、包声明和明确列出的检查为依据。当前机器的进程、市场数据时效、券商连接和模型可用性都需要独立核验。可导入、命令帮助、预演、模板和单项测试均不足以证明部署成功。研究、零资金观察、孵化和交易资格要分别核验。

## 方案与目标

- [设计方案索引](specs/README.md)和[四工厂目标规格](factory-architecture/strategy-factory-spec/README.md)记录设计约束、生命周期与目标流程。
- [独立化阶段计划](architecture/STANDALONE_EXTRACTION_PLAN.md)记录拆分目标与当时的进度。现行依赖和表结构归属见[运行边界](architecture/runtime.md)。
- [预测命中率研究计划](PREDICTION_HITRATE_85_PLAN.md)与[评分方案](specs/research/SCORE_85_SOLUTION_PLAN.md)中的数字是研究目标，不能当作实测收益、命中率或上线许可。
- [开发计划](superpowers/plans/)用于工作拆解和验收安排。已执行范围以对应版本的交付记录为准。

## 历史报告和证据

[归档索引](archive/README.md)记录迁移后的资料位置。旧命令、路径、包名、进程角色和测试数字只适用于记录中的版本与环境。

| 资料 | 用途 |
|---|---|
| [2026-12-24 结构重构与空库验收](reviews/cleanup-refactor-2026-12-24.md) | 查目录迁移、兼容期、五库初始化、八包回归和安装验证 |
| [2026-12-22 结构评估](reviews/项目结构深度解析与重构评估-2026-12-22.md) | 查看重构前的问题与建议 |
| [2026-11-04 能力复核](reviews/项目能力与四工厂审查-当前结论-2026-11-04.md) · [确认问题验收](reviews/四工厂确认问题修复验收-2026-11-04.md) | 查阅当时的抽样范围和限制 |
| [历史产品核查](CURRENT_PRODUCT_TRUTH.md) · [前端档案](archive/frontend/) | 追溯上游集成背景及已移除的前端范围 |
| [四工厂资料索引](factory-architecture/README.md) · [历次质量记录](strategy-factory-quality/) · [历史策略研究](archive/strategy-research/2026/README.md) | 查找旧设计、运行记录和门禁证据 |
| [旧版本依赖说明](archive/dependencies/README.md) · [旧运维脚本](archive/ops/) | 核对旧锁、迁移来源与废弃启动器 |

新增长期指南时在此页登记入口。带日期的报告保持原文，发现新问题时另记复核时间、版本和证据范围。
