"""Join the reviewed requirements to concrete local regressions and outstanding evidence."""

if __package__:
    from .roster import ROLES, validated
else:
    from roster import ROLES, validated
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
PLAN = ROOT / "策略工厂四工厂改造开发方案.md"
REVIEW = ROOT / "docs/reviews/策略工厂四工厂目标与能力文档深度审查报告.md"
PREFIX = {
    "s": "packages/strategy-factory/src/strategy_factory/application/",
    "m": "packages/akshare-mcp/src/akshare_mcp/services/",
    "q": "packages/aiask-quant-core/src/aiask_quant_core/",
    "f": "packages/strategy-factory/src/strategy_factory/",
}
# ID, source, existing regression file, explicit diagnostic selector, E2E dependency.
MAPPING = """D01 s:oos_freeze oos_freeze D01 交易日历维护岗提供覆盖完整冻结窗口的版本和更新回执，重放原封存
D02 s:tradeability_gate tradeability_gate D02_O04 逐日账本和撤销历史用于核对跨账户替换与复算
D03 s:backtest_filter multiple_testing_trial_denominator D03 试验注册表和盲窗访问日志用于注入错日同形矩阵与缺列
D04 m:execution/paper paper_fill_execution_price O11_O12 交易所版本及板块生效表用于验证订单类型和数量边界
D05 m:execution/paper horizon_scorer D05 共享现金和成交量回放器需对照三档资金及组合集中风险
D06 s:research/factor_research_builder factor_research_active_pool_fallback D06 带行业规模及退出标记的历史截面用于拆解成本后贡献
D07 m:incubation_factory/forward_verifier horizon_scorer D07 独立决策簇与标签到期表用于验证聚类区间，当前仅测行级函数
D08 m:market_event_sources market_event_sources D08 必需来源版本清单和失败水位用于补拉前后分母对账
D09 s:research/event_task_generator event_source_authenticity D09 事件影响模块待建，需冻结事件窗口和基准并接入实际成本
D10 f:contracts/factory_runs factory_run_contract D10 四厂共享接收账本需逐跳比对正反路径版本
D11 s:scheduling/feedback adapter_feedback_parity D11 同预算未入选对照队列和未打开窗口用于偏差检验
D12 f:cli/supervisor factory_worker_diagnostics D12 SLO批准版本与持久化积压游标用于跨日恢复
D13 PLAN quality_report_provenance D13 审批目录与证据索引需核验版本漂移和链接失效
D14 q:_validation_support multiple_testing_trial_denominator D14 需外部数值对照及冻结基准验证统计量尺度
O01 s:oos_maturity oos_maturity O01 自然成熟时钟与原对象可写仓库用于检查回写和复评
O02 s:services/readiness_service cycle_readiness_status O02 需真实装配的历史回放与实时截止双模式
O03 s:backtest_filter candidate_identity_evidence O03 家族归并器需同持仓不同名以及共同日期不足样本
O04 s:tradeability_gate tradeability_gate D02_O04 需已签证书存量索引与召回流程
O05 m:factor_candidate_compiler factor_research_queries O05 全公式历史前缀回放需固定版本和截面
O06 m:factor_candidate_compiler factor_validation_bootstrap O06 编译器到候选执行器逐股轨迹需正负模板和错误字段
O07 m:factor_mining_factory/factory multiple_testing_trial_denominator O07 点时成分和所有被淘汰搜索尝试需关联试验族
O08 s:research/factor_research_builder unmeasurable_is_not_zero O08 负向绑定需贯通验证入池与普通候选排序
O09 m:factor_mining_factory/factory shadow_factor_pool O09 正式池实际写入和退役事务需逐点注错重开读回
O10 m:signal_tracker paper_trading_bridge O10 原生信号与代理来源需跨执行和评审双向追溯
O11 q:storage/sqlite/paper_ledger paper_ledger_repository O11_O12 还需现金及持仓写点故障和并发重试对账
O12 m:execution/paper paper_fill_execution_price O11_O12 还需盘中与批量两路径及可成交限价双向矩阵
O13 m:incubation_factory/horizon_scorer horizon_scorer O13 还需多轮重启和终态去重
O14 m:incubation_pipeline promotion_gate O14 四类状态迁移须注入写入拒绝和读回不一致
O15 s:collect event_source_authenticity O15_O17 采集入口缺分钟截止参数，需核验首次取得与修订双时点
O16 m:market_event_sources market_event_sources O16 发布者谱系需补转载与冲突交叉验证
O17 s:opportunity event_task_generator O15_O17 需独立于信号列表的显式范围和空交集执行读回
O18 f:cli/run_market_event_ingest market_event_ingest_runner O18 需必需来源失败及补拉后的CLI与API和健康检查对照
O19 s:submission/feedback unmeasurable_is_not_zero O19 普通路径还需落库读回和下轮反馈使用记录
O20 f:cli/run_strategy_factory dispatch_universe_coverage O20 全分片运行需失联与仅观察场景以及正式接收对账"""


def assign(rows, path):
    """Import a complete project roster atomically. Appointment is not approval."""
    by_id = validated(path)
    if len(rows) != len(by_id) or {row["id"] for row in rows} != by_id.keys():
        raise ValueError("incomplete or duplicate registry")
    for row in rows:
        row.update(zip(ROLES, by_id[row["id"]]))


def validate(rows):
    expected = {
        f"{k}{n:02}" for k, m in (("D", 14), ("O", 20)) for n in range(1, m + 1)
    }
    if len(rows) != 34 or {r["id"] for r in rows} != expected:
        raise ValueError("missing or duplicate finding")
    for r in rows:
        if not all(
            r.get(k)
            for k in (
                "owner",
                "code",
                "existing",
                "task",
                "followup",
                "expected",
                "priority",
                "problem",
            )
        ):
            raise ValueError(r["id"])


def load():
    plan = PLAN.read_text().splitlines()
    report = REVIEW.read_text().splitlines()
    files = {p.name: p for p in ROOT.glob("packages/*/tests/test_*.py")}
    rows = []
    for line in MAPPING.splitlines():
        key, src, test, probe, followup = line.split(" ", 4)
        original, review = next(
            (i, s)
            for i, s in enumerate(report, 1)
            if s.startswith(("### " + key + "　", "| " + key + " ["))
        )
        priority = re.search(r"·?\s*(P[012])\b", review).group(1)
        spec = next(s for s in plan if s.startswith("| " + key + " |"))
        parts = [x.strip() for x in spec.split("|")]
        detail = next(
            s for s in plan if s.startswith("| " + key + " ") and "owner" in s
        )
        owner = detail.split("|")[1].strip()[4:].removesuffix(" owner")
        code = PLAN.name if src == "PLAN" else PREFIX[src[0]] + src[2:] + ".py"
        rows.append(
            dict(
                id=key,
                problem=parts[2],
                priority=priority,
                owner=owner,
                assignee="待项目负责人指定",
                backup="待指定",
                reviewer="待独立复核",
                source=f"{REVIEW.relative_to(ROOT)}#L{original}",
                task=parts[4 if key[0] == "D" else 3],
                code=code,
                existing=str(files[f"test_{test}.py"].relative_to(ROOT)),
                expected=parts[5],
                probe=probe,
                followup=followup,
            )
        )
    validate(rows)
    return rows


if __name__ == "__main__":
    for name in sorted({r["existing"] for r in load()}):
        print(name)
