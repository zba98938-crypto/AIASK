# 金融软件 MCP 服务

本包声明四个 stdio 服务。可导入或列出工具只证明本地入口存在。数据源连通性、客户端登录和账户权限都需要另行核实。

| 控制台命令 | Python 模块 | 能力与外部条件 |
|---|---|---|
| `aiask-finance-tdx` | `aiask_finance_mcp.tongdaxin.server` | pytdx 行情、分时、成交明细、财务与快照。可指定 `TDX_SERVER_IP` 和 `TDX_SERVER_PORT`。 |
| `aiask-finance-em` | `aiask_finance_mcp.eastmoney.server` | efinance 提供的行情、基金、债券和相关查询，需网络。 |
| `aiask-finance-ths` | `aiask_finance_mcp.tonghuashun.server` | 依赖可选 easytrader 与兼容客户端，可配置 `THS_BROKER` 和 `THS_CLIENT_PATH`。账户查询、下单和撤单受环境限制。 |
| `aiask-finance-qmt` | `aiask_finance_mcp.qmt.server` | 依赖另行准备的 MiniQMT 客户端和 SDK。账户配置涉及 `QMT_PATH`、`QMT_ACCOUNT` 和 `QMT_ACCOUNT_TYPE`。 |

## 安装和配置

参见[项目依赖指南](../../docs/ops/dependencies.md)和[本包声明](pyproject.toml)。标准依赖包括 `pytdx==1.72` 和 `efinance==0.5.8`。同花顺的 `tonghuashun` 额外依赖需单独评估兼容性。安装 `all` 也不会提供 MiniQMT 客户端或 SDK。

Agent 默认从项目 `.aiask-local/agent/mcp_servers.json` 读取配置，可使用 `AIASK_AGENT_MCP_CONFIG` 指向项目内的其他文件。参阅[项目内存储](../../docs/ops/project-local-state.md)和[示例结构](mcp_servers_example.json)。示例含默认启用的行情服务。先核对现有配置并按需合并，勿直接覆盖用户文件。将 `command` 设为已安装服务的解释器绝对路径，`args` 设为 `["-m", "aiask_finance_mcp.tongdaxin.server"]` 等对应模块参数。未获授权的服务保持禁用。

同花顺和 QMT 的实盘工具默认关闭，服务端另查对应的写入开关和券商确认令牌。不要把真实令牌、凭据、账户或客户数据写入仓库。配置、工具发现和离线测试均不授予下单或撤单权限。

## 离线回归

从仓库根目录使用[隔离测试配置](../../CLAUDE.md)。行为验证使用项目测试夹具和替身，不需要连接真实券商。

```bash
/opt/miniconda3/envs/aiask/bin/python -B -m pytest -p no:cacheprovider -q packages/finance-mcp-servers/tests
```

其他包与角色见[文档导航](../../docs/README.md)。
