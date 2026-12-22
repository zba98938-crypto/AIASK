# 运维验证脚本

此处的脚本不属于自动收集的单元测试。运行前核对[脚本清单](../../docs/ops/scripts.md)和[隔离目录](../../docs/ops/project-local-state.md)。不要用诊断输出代替 pytest 的行为断言。

| 脚本 | 调用范围 |
|---|---|
| [verify_installed_delivery.py](verify_installed_delivery.py) | 指定独立安装解释器和项目的 `.aiask-local/tmp`，在隔离进程中检查安装产物、七个 stdio 服务与独立运行体。临时数据库与离线调用不代表真实行情和券商可用。 |
| [analyze_strategy_quality.py](analyze_strategy_quality.py) | 访问配置的数据库适配器，查询策略、生命周期与质量指标。适配器可能初始化结构。 |
| [check_incubation_factory_50_rounds.py](check_incubation_factory_50_rounds.py) | 请求孵化运行体进行 50 轮 dry-run，写 JSON 报告。准备运行环境可能访问数据库和提供方。 |
| [run_factory_verification.py](run_factory_verification.py) | 旧版实跑脚本，引用已移除的连接入口。请按[当前工厂 CLI](../../docs/architecture/runtime.md)选择安装版本对应的入口。 |

新增诊断脚本使用 `check_*.py`，在脚本清单中登记实际写入和外部调用。版本回归测试放在对应包的 `tests/` 中。
