# DEV-V1 运维脚本归档

DEV-V1 落地、灰度、产出密度提升过程中产生的辅助脚本。

日常检查使用 [run_dev_v1_ops.py](../../ops/run_dev_v1_ops.py)。先查阅[执行说明](../../../docs/ops/scripts.md)与[项目内存储约定](../../../docs/ops/project-local-state.md)。本目录记录旧版实验过程，灰度命令可能访问外部数据或写入数据库。下面的三个验证入口使用固定输入和模拟数据库，不会启动工厂。

---

## 目录结构

```
scripts/legacy/dev_v1_ops/
├── README.md                    # 本文件
├── verify/                      # 端到端验证脚本(无副作用)
├── query/                       # DB 查询/探针(无副作用)
└── gray/                        # 旧灰度运行器，可能写入数据库
```

---

## verify/ — 端到端验证脚本

不修改 DB,纯逻辑/接口验证。

| 脚本 | 作用 | 验证维度 |
|---|---|---|
| `_verify_v5_pr1_isolated.py` | V5-PR-1 隔离验证 | 通过公开接口计算多重检验指标，核对质量报告是否保留结果 |
| `_e2e_v5_pr1.py` | V5-PR-1 端到端验证 | 走完整 `run_submission_quality_gate` 流程,验证 V5-PR-1 注入字段最终落入返回结果 |
| `_e2e_p0_p1_force.py` | P0+P1 端到端 5 步验证 | toggle 解析 + P0 路径 ON/OFF 对照 + P1 intake/runner 路径 |

P0/P1 入口复用 `run_dev_v1_ops.py verify`。两个 V5 入口分别检查指标计算和完整的提交质量门禁。

### 用法示例

```powershell
# 跑 V5-PR-1 隔离验证(看 DSR 是否产出非空值)
python scripts/legacy/dev_v1_ops/verify/_verify_v5_pr1_isolated.py

# 跑 V5-PR-1 端到端(走 submission_gate 完整流程)
python scripts/legacy/dev_v1_ops/verify/_e2e_v5_pr1.py

# 跑 P0+P1 端到端 5 步(已被 run_dev_v1_ops.py verify 封装)
python scripts/legacy/dev_v1_ops/verify/_e2e_p0_p1_force.py
```

---

## query/ — DB 查询/探针

读 DB,不写。用于状态监测、基线分析。

| 脚本 | 作用 |
|---|---|
| `_query_incubation_status.py` | 全方位查孵化工厂状态(strategies/accounts/quality_reports/events/24h活动)|
| `_query_p0_baseline.py` | 历史 quality_reports P0 解封基线扫描(D 级 + Gate-B passed 的候选数) |
| `_check_v5_pr1_in_db.py` | 抽查最新 quality_reports 中 V5-PR-1 注入字段是否出现 |

**这些脚本的功能已被 `run_dev_v1_ops.py status` 子命令封装。**

### 用法示例

```powershell
# 查孵化工厂全景(已被 run_dev_v1_ops.py status 封装)
python scripts/legacy/dev_v1_ops/query/_query_incubation_status.py

# 跑历史 reports 的 P0 解封基线分析
python scripts/legacy/dev_v1_ops/query/_query_p0_baseline.py

# 抽查最近 5 条 reports 是否有 V5-PR-1 字段
python scripts/legacy/dev_v1_ops/query/_check_v5_pr1_in_db.py
```

---

## gray/ — 灰度运行器

会写 DB(跑 cycle 或 intake)。这些脚本是研发调研期间的调度器原型,
现已被 `run_dev_v1_ops.py` 各子命令(`cycle` / `intake` / `full`)替代。

| 脚本 | 作用 | 现在用什么替代 |
|---|---|---|
| `_gray_phase1_runner.py` | 灰度阶段 1 单 cycle 执行器(P0 toggle ON 验证) | `run_dev_v1_ops.py cycle` |
| `_gray_phase_full.py` | 多 cycle 灰度执行器(最多 5 cycle 红线监控) | `run_dev_v1_ops.py full`(单 cycle) + 循环 |
| `_test_density_cycle.py` | 产出密度提升测试 cycle | `run_dev_v1_ops.py cycle` |
| `_run_incubation_factory.py` | 直接调 IncubationFactoryRunner.run_once() | `run_dev_v1_ops.py intake` |

**优先用 `run_dev_v1_ops.py` 一站式脚本**,这些脚本只在需要特殊逻辑(比如多 cycle 红线监控)时再用。

### 用法示例

```powershell
# 跑灰度阶段 1(单 cycle + 红线检查)
python scripts/legacy/dev_v1_ops/gray/_gray_phase1_runner.py

# 跑多 cycle(最多 5 cycle,产 paper 账户后退出)
python scripts/legacy/dev_v1_ops/gray/_gray_phase_full.py

# 跑产出密度测试 cycle(同 _gray_phase1 但用新参数)
python scripts/legacy/dev_v1_ops/gray/_test_density_cycle.py

# 直接跑 IncubationFactoryRunner(已被 run_dev_v1_ops.py intake 封装)
python scripts/legacy/dev_v1_ops/gray/_run_incubation_factory.py
```

---

## 历史记录

早期记录提到的灰度日志、决策日志和 2026 年 5 月过渡方案未随当前检出提供。保留现有历史证据，运行结果按原版本解读。当前目录与入口请查阅[项目文档](../../../docs/README.md)和[工厂运行说明](../../factories/README.md)。
