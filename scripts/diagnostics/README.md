# 只读诊断

在源码检出根目录执行。前两项检查只读清单、路径、文档和源码结构。后两个命令需要一个已有的 SQLite 副本，示例使用[项目内存储](../../docs/ops/project-local-state.md)下的证据目录。

```bash
PY=/opt/miniconda3/envs/aiask/bin/python
DB="$PWD/.aiask-local/evidence/copy.sqlite3"
"$PY" -B scripts/diagnostics/check_script_inventory.py
"$PY" -IB scripts/diagnostics/check_source_structure.py
"$PY" -B scripts/monitoring/monitor_position_aging.py "$DB"
"$PY" -B scripts/monitoring/monitor_signal_alignment.py "$DB"
```

两项监控都使用只读 URI 并启用 query_only，文件不存在时直接失败。省略路径时依次查看 `AIASK_SQLITE_PATH`、`AKSHARE_MCP_SQLITE_PATH` 和运行目录的 `data/db/akshare_mcp.sqlite3`。原 `tools/` 下的同名入口已退役，现行命令见[入口迁移清单](../../docs/ops/entrypoint-migration.md)。

持仓年龄缺失会单独展示。信号覆盖率按持仓策略去重，统计历史上曾出现退出信号的策略，不能据此推断每笔持仓都有适用的退出信号。其他脚本的读写、联网与进程行为见[运维清单](../../docs/ops/scripts.md)。
