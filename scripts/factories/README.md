# 工厂兼容入口

新代码通过[包内 CLI](../../docs/architecture/runtime.md)选择运行体。此目录保留源码检出的旧命令。工厂诊断位于 [diagnostics/factories](../diagnostics/factories/)，持续观测位于 [monitoring](../monitoring/)，写入与维护位于 [ops/factories](../ops/factories/)。逐项读写范围见[运维脚本清单](../../docs/ops/scripts.md)。

从源码根目录预览 supervisor 计划，不启动子进程。

```bash
export AIASK_PROJECT_ROOT="$PWD"
export AIASK_FACTORY_PYTHON=/opt/miniconda3/envs/aiask/bin/python
. ./scripts/project_runtime.sh
"$AIASK_FACTORY_PYTHON" -B -m strategy_factory.cli.supervisor --dry-run
```

- `run_all_factories.py` 和 `run_three_factories.py` 均调用 supervisor，默认监管策略、因子挖掘、孵化和市场事件摄取四个进程。
- SignalTracker 另行启动。[伴随服务入口](../ops/run_sidecars.py)同时管理因子定时计算、每日市场同步和 Agent HTTP。
- `run_incubation_once.py` 调用手动单轮入口，正常执行可能落库。`run_strategy_factory_quality_session.py` 是独立验证会话，也可能运行工厂、写入证据或调用模型。
- 调查既有记录时先使用[只读监控](../diagnostics/README.md)。还需查看进程与本机 Agent 时，参见[工厂诊断](README_DIAGNOSTICS.md)。
