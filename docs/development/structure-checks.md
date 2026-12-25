# 源码结构与验收规则

在仓库根目录运行。使用[开发解释器或独立验证环境](../ops/dependencies.md)。

```bash
PY=/opt/miniconda3/envs/aiask/bin/python
make check PY="$PY"
"$PY" -B -m pytest -p no:cacheprovider -q packages/aiask-quant-core/tests/test_source_structure.py
```

`make check` 只读本地文件。它依次核对依赖配置、[脚本清单](../ops/scripts.md)与[退役入口](../ops/entrypoint-migration.md)、[源码结构](../../scripts/diagnostics/check_source_structure.py)。`make test-root` 先运行这些检查，再收集全部用例、验证两种导入顺序并运行根测试。单独运行量化核心套件也会验证结构规则。

## 失败时从哪里查起

| 报错 | 核对方法 |
|---|---|
| 包或模块依赖 | 用[依赖图声明](../architecture/runtime-boundary.json)与八个包的发行名、导入名、直接依赖核对。跨包调用工厂使用 `strategy_factory.api` 或 `strategy_factory.runtime`。根据报告的环路检查顶层导入、相对导入与条件分支。 |
| 路径与入口 | 修改实际调用者和清单。启动环境由仓库启动器选择，包内不能就地重写源码搜索路径。检查部署模板、技能、现行文档、相对链接和 `-m` 目标。金融技能中的代码目录、源文件和测试写全相对仓库根的路径，确保可识别所属包。模块入口需要主程序保护条件或包的 `__main__.py`。 |
| LLM 实现归属 | 配置与异常位于 [strategy_llm](../../packages/akshare-mcp/src/akshare_mcp/services/strategy_llm/)，复用 [llm_protocol](../../packages/akshare-mcp/src/akshare_mcp/services/llm_protocol.py)。新增协议解析器先核对已有实现和输入语义。 |
| 日志位置 | 消息中保留业务动作、参数与错误类型。由 `LogRecord` 提供 `name`、`module`、`filename`、`lineno` 和 `funcName`。CLI 日志展示记录产生时的文件和行号。 |

检查器静态分析生产源码，不导入业务包。包依赖覆盖函数内导入，初始化环路排除函数体和常见的类型检查分支。能识别字面量和部分可确定前缀的动态导入，任意运行时拼接、插件加载和所有隐式包导入仍需行为验证。部署与技能检查只解析本地目标。归档、历史报告及迁移清单的旧入口有各自的证据语境。

## 规模变更

生产 Python 模块按物理行统计，函数按 AST 定义至结束行统计，含嵌套定义和异步函数。普通模块上限 800 行，普通函数上限 120 行。现有超限项在[规模记录](../architecture/source-size-reviews.json)按路径和限定名锁定行数。每项关联保留原因和复核内容。已缩短的项同步降低限值，低于门槛或删除的项移出清单。

首次登记以 `20c852e` 的源码为基准。目录迁移保留原有工作流、模型请求、字段契约和成对模拟循环，复核点按职责列出。新增项先考虑拆分。确有必要保留完整的数据声明或计算时，在同一变更中给出原因与对照测试。超过 1,000 行的模块需说明职责和拆分边界，超过 200 行的函数请由独立审查者核对计算顺序、错误语义和测试。限值是当前上限，禁止按扫描结果自动提高。

## 交付范围

[GitHub Actions](../../.github/workflows/tests.yml)在 Linux 的 Python 3.12、3.13 下分别运行根套件和八个独立包。根任务额外构建[当前提交代码图](code-graph.md)、验证技能档案、安装后的控制台入口与 MCP 契约。HTTP 路由与许可清单由 Agent 回归核对。安装态检查在独立进程和临时库中运行，具体方法见[测试索引](../../scripts/testing/README.md)。本地与远端结果分开记录。
