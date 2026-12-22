# SQLite 迁移与只读审计

在已经加载源码路径或安装了项目包的解释器中运行。示例从仓库根目录执行，替换为[项目内存储](project-local-state.md)中的现有一致性副本。使用自有的离线副本，避免受正在写入的实例影响。若原库采用 WAL，请使用 SQLite 一致性备份，单独复制主文件可能漏掉最近的事务。

```sh
PY=/opt/miniconda3/envs/aiask/bin/python
"$PY" -B -m strategy_factory.cli.audit_schema --db "$PWD/.aiask-local/evidence/copy.sqlite3"
```

命令以只读 URI 和单个读事务打开现有文件。退出码 0 表示已知版本及必需对象匹配，1 表示存在阻断原因。它不创建库、不更新台账、不回填数据。缺失、未验证或被修改的版本需要离线检查。不要手工刷新 checksum 来清除告警。

| 返回字段 | 含义 |
|---|---|
| `applied_versions` | 库中登记的 app_core 版本，不能单独证明 SQL 已执行 |
| `blocking_reasons` | 文件缺失、台账缺口、校验值不符、必需对象缺失或定义变更 |
| `owners` | 各领域的实际和预期对象数及 SHA-256 指纹 |

[SQLite 归属](../architecture/runtime.md)按领域维护。quant-core 拥有连接、迁移台账、app_core、市场与向量基础结构。工厂包维护 `strategy_runtime` 的 DDL、版本清单和仓储注册。两者可共用同一文件和事务。

结构清单来自基线 `53fc4d9` 在空 SQLite 上依次运行的五个 SQL、市场、工厂和向量初始化器。以 `sqlite_schema.sql` 规范化后的记号计算每个对象的摘要，忽略格式、注释及可选的 IF NOT EXISTS，保留字面值、列顺序、约束、索引、视图与触发器定义。共检查 411 个显式对象，其中迁移台账和 app_core 19 个、市场 166 个、工厂 171 个、向量 55 个。SQLite 内部表、FTS 自动影子表及业务扩展对象不属于该集合。相同结构不证明历史数据变换已执行，也不能证明业务数据质量。

原始 SQL 文件不可原位修改。新版本必须新增 SQL、经审查的版本清单与升级测试。应用启动前核对完整已登记前缀、文件和已登记对象。每个待执行版本在独立事务内先验证结构再记账。版本检查失败时连接关闭，后续请求重新验证。未注册工厂的独立 quant-core 可只使用其自身领域，完整审计命令始终包含工厂清单。
