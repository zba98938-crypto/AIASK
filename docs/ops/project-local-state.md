# 项目内存储

源码根目录与运行资料分开管理，二者都在同一项目文件夹中。普通检出以仓库根为项目目录，位于 `.worktrees/<分支>/` 的检出使用外层项目。安装在项目 `.aiask-local/` 下的包可直接识别项目。其他安装方式需要显式指定 `AIASK_PROJECT_ROOT`，或者从能识别的项目目录启动。

| 相对项目根的目录 | 用途 |
|---|---|
| `.aiask-local/agent/` | Agent 会话、行动意图、研究记录、网关及 MCP 配置 |
| `.aiask-local/runtime/data/db/` | 行情与工厂数据库、任务板 |
| `.aiask-local/runtime/` | 日志、进程状态、缓存、候选归档、研究报告、ReferenceHost |
| `.aiask-local/tmp/` | 测试 HOME、测试数据库和隔离进程的临时资料 |
| `.aiask-local/envs/`、`.aiask-local/releases/` | 项目专用安装环境和可交付产物 |
| `.aiask-local/evidence/`、`.aiask-local/refactor/` | 本地核对记录、重构过程与验收工件 |

`.aiask-local/` 已被 Git 忽略。限制本机访问权限，不要强制提交或把该目录加入代码索引。执行 Git 清理前要检查范围，尤其避免 `git clean -fdx`。删除此目录可能造成真实数据永久丢失。

## 启动

从准备使用的源码检出根目录启动。以下命令准备运行临时目录并显示进程计划，不启动工厂子进程。

```bash
export AIASK_PROJECT_ROOT="$PWD"
export AIASK_FACTORY_PYTHON=/opt/miniconda3/envs/aiask/bin/python
source "$AIASK_PROJECT_ROOT/scripts/project_runtime.sh"
"$AIASK_FACTORY_PYTHON" -B -m strategy_factory.cli.supervisor --dry-run
```

安装模式使用[项目内独立 Conda prefix](dependencies.md) 的 Python。验证安装产物时清除源码 `PYTHONPATH`，同时取消指向源码检出的 `AIASK_PROJECT_ROOT`，以免子进程重新选择源码。见[运行边界](../architecture/runtime.md)。如需覆盖，`AIASK_RUNTIME_HOME`、`AIASK_AGENT_HOME`、`AIASK_SQLITE_PATH`、`AKSHARE_MCP_SQLITE_PATH` 和 `STRATEGY_FACTORY_TASK_BOARD_PATH` 使用项目内绝对路径或相对项目的路径。路径解析会拒绝指向项目外的软链接或父目录。不要将旧部署中的机器路径复制到新配置。

## 运维脚本与外部安装器

命令行指定的可写数据库、备份和报告应使用项目内绝对路径，或相对项目根的路径。切换工作目录不会把这些输出转移到当前目录。数据库还会检查同名的 `-journal`、`-wal` 和 `-shm` 链接。只读输入依据各脚本的参数说明解析，例如历史回放的 `--source-db` 可读取操作者指定的外部文件，`--shadow-db` 只能写入项目内。

质量审计和逐表备份默认分别输出到运行目录的 `reports/data_quality_report.json` 和 `backups/tables/`。表导出仅保留行数据。需要恢复数据库结构时请保留 SQLite 数据库及关联文件。

Tushare 客户端在进程内接收配置。代理检查命令默认把结果写入 `config/tushare_proxy_whitelist.json`，路径相对运行目录。运行时优先使用指定的 `TUSHARE_WHITELIST_PATH`，其次读取项目内的结果，未生成时使用包内示例。

仅允许项目内写入的环境中，**不要运行** `scripts/encoding/install.ps1` 和 `scripts/dependencies/install_hermes_plugin.py`。前者修改 Windows 用户的 PowerShell 配置与持久环境变量，后者写入外部 Hermes 配置目录。两者均不属于项目本地部署流程。

## 迁移与检查

1. 先确认相关进程、数据库连接和写入任务都已退出。完整保留数据库以及同名 WAL、SHM、附件和配置，逐文件核对内容与目录清单。
2. 行情库和 Agent 会话库用途不同。发现旧路径缺失时先确认来源，不要把验收库、样例或旧快照当成生产数据。
3. `scripts/diagnostics/` 中的持仓与信号监控以只读方式开库。缺库时先核实路径和数据来源。历史部署的命令及测量结果见 [数据源记录](../DATA_SOURCES.md)。
4. 使用新检出或已验收产物启动。同机旧副本和旧版命令可能仍使用旧路径。此目录策略覆盖项目管理的文件，调用者提供的外部工具和任意终端命令仍需单独约束。
