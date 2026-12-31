# 四工厂 P9 影子基线

每日收盘前由调度负责人冻结一个交易日的计划。用 strategy_factory.contracts.evidence.digest(plan) 计算规范 JSON 摘要，独立归档计划、摘要和冻结时间。观测时使用原摘要，不得按执行结果重建分母。下例仅含合成数据。

~~~json
{
  "session": "2026-10-08",
  "frozen_at": "2026-10-07T07:00Z",
  "cutoff": "2026-10-08T08:00Z",
  "task_key": "idempotency_key",
  "tasks": {"events-1008": "market_event_ingest"},
  "codes": ["000001", "000002"],
  "sources": {"events-1008": {"required": ["source-a"], "auxiliary": [], "incomparable": []}},
  "batches": {"batch-1008": {"shard-1008-a": ["000001"], "shard-1008-b": ["000002"]}}
}
~~~

## 执行与观测

在已初始化的隔离纸上库，调用 strategy_factory.application.scheduling.frozen_batch.enqueue_batch(db, plan, expected_hash, batch_id, requested_at) 并等待返回。该调用写外部派发表，每片最多 40 个去重代码，整批事务提交。使用独立外部队列消费者领取。同一编号重送不会重置已领取或已终结的记录。普通临时派发不具备冻结计划绑定。

在已安装项目包的环境对离线快照执行下列只读命令。没有故障记录时省略 --incidents。

~~~sh
python -m strategy_factory.cli.service_baseline snapshot.db plan.json --digest "$PLAN_DIGEST" --as-of 2026-10-08T17:00Z --incidents incidents.json
~~~

故障记录以计划键索引，每项提供 run_id、event_at 和 observed_at。仅在同一运行有多次尝试、最近启动不早于观测、最终成功时计算从事件到完成的秒数。未恢复项单列年龄。单个计划键只支持一条故障记录。

## 解释与验收

| 责任组件 | 分母和观测方式 |
| --- | --- |
| 发布与运维 | 按计划任务统计执行、成功、截止前完成、重试和排队。各厂耗时从请求到完成，按最近秩计算 P50、P95、P99。 |
| 行情 | 按计划证券统计交易日收盘至截止时点内可用的有效日线。更新时间只代表当前快照记录，历史时点需归档对应快照。 |
| 事件摄取 | 按任务和来源分层计数，辅助来源不能抵消必需来源缺失。 |
| 策略工厂 | 按批次及全日冻结分片分别对账。缺少计划摘要、批次或范围时排除回执，保留分母。到期队列按上海市场收盘时刻计算，复核记录按观测时点截取。 |

零分母的比例为空。技术执行、正式提交、正式接收分别判定。命令退出码 0 只表示生成报告。阈值和升级时限待项目负责人批准，compliant 保持为空。合成演练不可计入 P10 业务签收。
