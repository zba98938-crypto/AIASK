# 测试与安装验收索引

从源码根目录执行。根和八个包的 conftest 都在收集前安装 hermetic，隔离 HOME、运行目录、环境文件与数据库。不要通过设置全局 PYTHONPATH 把另一份检出混入测试。测试需要定位源码时，用 `aiask_quant_core.testing.checkout_root(__file__)` 从用例位置向上查找。

| 范围 | 入口与用途 |
|---|---|
| 根收集、顺序与全量 | `make test-root`：依赖、脚本清单、[源码和文档结构](../../docs/development/structure-checks.md)、根收集、正反两种导入顺序和根回归。单查顺序用 `make test-order`。 |
| 包级回归 | `make test`：依次进入八个包运行各自的 tests。可设置 `PY` 指向项目内已安装依赖的解释器。 |
| 交付入口 | [Agent](../../packages/agent/tests/delivery/)、[行情同步](../../packages/akshare-mcp/tests/delivery/)、[工厂](../../packages/strategy-factory/tests/delivery/) 的启动、子进程及安装探针行为。独立安装见下文。 |
| 存储与迁移 | [核心](../../packages/aiask-quant-core/tests/schema/)验证正式迁移、重复初始化及漂移；[工厂](../../packages/strategy-factory/tests/schema/)验证注册、所有权、指纹和审计。 |
| Agent | [图谱构建与查询](../../packages/agent/tests/code_graph/)、[备用 HTTP](../../packages/agent/tests/test_fallback_http.py)；[集成测试](../../packages/agent/tests/integration/)需要单独配置，不能作为离线运行承诺。 |
| 业务与接口 | 各包的 tests 根保留业务回归；包括研究冻结、纸上交易、权限、数据服务、四类金融客户端、技能与参考宿主。 |

## 手动场景与运维脚本

[scenarios](scenarios/) 中的 `probe_real_adapter_init.py`、`check_p1_integration.py` 和 `check_p2_contract_unification.py` 使用一次性数据库。行情探测、回放与回测应分别核实数据来源、输出路径和联网要求，不能批量当作离线测试运行。

此处的脚本不属于自动收集的单元测试。运行前核对[脚本清单](../../docs/ops/scripts.md)和[隔离目录](../../docs/ops/project-local-state.md)。不要用诊断输出代替 pytest 的行为断言。

| 脚本 | 调用范围 |
|---|---|
| [verify_installed_delivery.py](verify_installed_delivery.py) | 指定独立安装解释器和项目的 `.aiask-local/tmp`，在隔离进程中检查安装产物、七个 stdio 服务与独立运行体。临时数据库与离线调用不代表真实行情和券商可用。 |
| [strategy-execution-audit-acceptance.py](strategy-execution-audit-acceptance.py) | 核对策略执行审计；先确认选定的数据库和写入参数。 |
| [check_silent_exception_swallows.py](check_silent_exception_swallows.py) | 离线检查异常处理。 |
| [analyze_strategy_quality.py](analyze_strategy_quality.py) | 访问配置的数据库适配器，查询策略、生命周期与质量指标。适配器可能初始化结构。 |
| [check_incubation_factory_50_rounds.py](check_incubation_factory_50_rounds.py) | 请求孵化运行体进行 50 轮 dry-run，写 JSON 报告。准备运行环境可能访问数据库和提供方。 |
| [run_factory_verification.py](run_factory_verification.py) | 默认单轮只读核对，完整 JSON 存在运行目录的 reports/testing/factory_run_result.json。显式 --execute 会执行可写孵化流程，可能影响模拟账户。 |

## 独立安装复核

安装产物随附的检查器可从项目下的 `.aiask-local/releases/<版本>/tools/` 直接运行。检查过程会建立独立临时目录，短时启动安装环境的命令并完成七次 MCP 初始化、工具枚举和正常关闭。必须使用安装了八个 wheel 的项目内解释器，源码可编辑安装无法通过此项核验。

单独验证工厂包能否脱离行情宿主运行时，可启用 [clean-install 测试](../../packages/strategy-factory/tests/test_clean_install_e2e.py)。在源码根目录准备好带有构建依赖和运行依赖的离线 wheel 目录，使用已经安装了 pytest 的项目内解释器执行下列命令。所选 wheel 目录须在项目内。设置该变量会关闭 pip 的在线索引。

```bash
AIASK_RUN_CLEAN_INSTALL_E2E=1 AIASK_TEST_WHEELHOUSE="${WHEELHOUSE:?请指定项目内的 wheel 目录}" \
  "$PY" -B -m pytest -p no:cacheprovider -q packages/strategy-factory/tests/test_clean_install_e2e.py
```

该检查只安装量化核心、策略工厂和相应第三方依赖，核对导入来源，并通过独立模式执行四个单轮调用。它不会验证生产行情是否可用。

新增诊断脚本使用 `check_*.py`，在脚本清单中登记实际写入和外部调用。版本回归测试放在对应包的 `tests/` 中。
