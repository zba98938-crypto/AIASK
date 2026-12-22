# 只读诊断

在仓库根目录运行下列命令，可把数据库文件作为第一个位置参数传入。省略参数时，依次读取 `AIASK_SQLITE_PATH`、`AKSHARE_MCP_SQLITE_PATH`，最后使用运行目录下的 `data/db/akshare_mcp.sqlite3`。

```sh
PY=/opt/miniconda3/envs/aiask/bin/python
"$PY" scripts/diagnostics/monitor_position_aging.py /path/to/copy.sqlite3
"$PY" scripts/diagnostics/monitor_signal_alignment.py /path/to/copy.sqlite3
```

两个脚本使用 SQLite 只读 URI 并启用 query_only，文件不存在时直接失败。原 `tools/` 同名命令仍可用。持仓年龄缺失会单独展示。信号覆盖率按持仓策略去重，统计历史上曾出现退出信号的策略，不能据此推断每笔持仓都有适用的退出信号。
