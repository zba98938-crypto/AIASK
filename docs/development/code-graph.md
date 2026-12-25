# 当前提交的代码图

在干净的 Git 检出根目录运行 `make code-graph PY="$PY"`。解释器按[依赖说明](../ops/dependencies.md)选择。构建过程只解析源文件，使用 Python 标准库，无需下载工具、连接服务或打开业务数据库。脚本按根 `pyproject.toml` 的安装清单收集所有包的受版本管理源码。入口来自各包的 `[project.scripts]`、`__main__.py` 和模块的主程序保护条件。

产物位于项目内 `.aiask-local/evidence/code-graph/<完整提交号>/`。项目的 `.worktrees/` 下的关联检出共享外层存储，仍以各自的提交和源码为准。每次生成记录提交、Git 树、源码状态和 UTC 时间。发布前再次校验工作树。源文件缺失、声明的命令模块或入口函数不存在或构建期间提交改变都会中止发布。重新构建同一版本可执行以下命令。

```sh
"$PY" -B scripts/code_graph/build_aiask_code_graph.py --clean
```

保留自己的资料时，请放在生成目录之外。`--clean` 会替换旧的受管输出，遇到未登记文件则停止。保留自动创建的语料可加 `--keep-corpus`。使用项目内已有的 `--graph`、`--corpus` 或选择已安装的 `--engine graphify` 会生成标记为导入的资料，保存在 `code-graph/imports/` 下，与自动查询隔离。

单独运行语料、提取或整理脚本时，输出须指向 `.aiask-local/evidence/code-graph/scratch/` 下的独立空目录。只有未修改且清单完整的实验语料允许由语料脚本使用 `--clean` 重新生成。已有提交的图和语料由主构建器统一管理。查询时校验核心图、摘要、端点清单的文件摘要，并确认各包子图存在。

在允许通用只读工具的 Agent 工作区运行 `agent_code_graph_query`，默认只查询当前干净检出对应的图。工作区缺少 Git 仓库、图缺失、来源不匹配或源码有修改时返回 `CODE_GRAPH_UNAVAILABLE`。手动指定 `graph_dir` 或 `AIASK_CODE_GRAPH_DIR` 可只读查询工作区内的历史图。文件路径不得经符号链接跳转。历史图的程序关系只适用于原始版本。

`curated/CURATED_SUMMARY.json` 记录包、命令、端点和规模。图中的调用关系是静态推断，动态注册和运行时分派以真实接口测试为准。当前路由应使用隔离运行目录下的 `export_live_routes.py --out` 导出，再用 `check_endpoint_drift.py --live-routes` 检查。详见[脚本清单](../ops/scripts.md)。

## 历史资料

[2026-05-29 代码图](../../reports/code-graph/full-2026-05-29/curated/CURATED_REPORT.md)保存当时的目录和接口统计。旧版端点清单仍可用于复核历史差异。[路由快照](../../reports/code-graph/live-routes.json)保留用于比较当前方法和路径。[许可清单](../../reports/code-graph/endpoint-allowlist.json)仍用于当前路由检查。新图不覆盖这些文件。
