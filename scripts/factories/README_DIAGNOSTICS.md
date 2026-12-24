# 工厂健康诊断

[diagnose_factory_health.py](../monitoring/diagnose_factory_health.py) 通过 SQLite 只读 URI 核查数据库，同时读取本机进程并访问 `http://127.0.0.1:8765/health`。它不会启动工厂或 Agent。只希望离线查库时，选用[只读持仓和信号监控](../diagnostics/README.md)或[结构审计](../../docs/ops/schema-audit.md)。

## 使用已有副本

在项目根目录执行，替换为项目内准备好的数据库副本。省略 `--db` 时脚本会解析默认运行库。加上 `--output` 时会写指定报告文件。

```bash
PY=/opt/miniconda3/envs/aiask/bin/python
DB="$PWD/.aiask-local/evidence/copy.sqlite3"
"$PY" -B scripts/monitoring/diagnose_factory_health.py --db "$DB" --verbose
```

数据库副本代表复制时刻，HTTP 和进程检查代表执行时刻。二者时间不同，应分别标注，尤其在本机未启动服务时。

## 判读结果

| 维度 | 观察点 |
|---|---|
| supervisor 与 Agent | 四个工厂的进程、独立伴随进程与本机 HTTP 健康响应 |
| 信号与订单 | 最近信号日期、非零信号到模拟订单、订单到成交的转换 |
| 持仓与证据 | 持仓闭合、前向收益、执行审计以及策略生命周期分布 |

查看每项的缺失、阻塞、警告和失败原因，核对数据时间、样本范围与进程状态。多数值为零可能来自数据缺失、从未产生有效样本或真实测量为零。未满足审计要求时保留阻塞原因，避免手工改表或调整门槛。诊断报告不授予交易资格。

更多入口见[运行边界](../../docs/architecture/runtime.md)、[项目内存储](../../docs/ops/project-local-state.md)及[脚本影响清单](../../docs/ops/scripts.md)。
