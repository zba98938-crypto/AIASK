"""多引擎调度器 — 根据市场状态和历史表现动态分配搜索预算。"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from typing import Any, Callable

from .base import FactorCandidate, SearchBudget, SearchEngine
from ..._factor_search_budget import SearchRunControl, active_search_control

logger = logging.getLogger(__name__)


class EngineScheduler:
    """多引擎调度器。

    预算分配策略：
    - 探索期（因子池 < 50）：LLM 40% + GP 30% + MCTS 20% + Rule 10%
    - 稳定期（因子池 50-200）：GP 35% + Rule 25% + LLM 20% + MCTS 20%
    - 衰减期（活跃因子衰减 > 30%）：LLM 30% + GP 30% + MCTS 30% + Rule 10%
    """

    def __init__(self, *, db_provider: Callable[[], Any] | None = None):
        self._db_provider = db_provider
        self._engines: dict[str, SearchEngine] = {}
        self._last_engines_used: list[str] = []
        self._last_runs: dict[str, dict[str, Any]] = {}
        self._quality_feedback: dict[str, deque[dict[str, int]]] = {}
        self._register_default_engines()

    @property
    def last_engines_used(self) -> list[str]:
        return list(self._last_engines_used)

    def _register_default_engines(self):
        """注册默认引擎。"""
        from .llm_engine import LLMSearchEngine
        from .gp_engine import GeneticProgrammingEngine
        from .mcts_engine import MCTSSearchEngine
        from .rl_engine import RLAlphaGenEngine
        from .rule_engine import RuleSeedEngine

        self._engines = {
            "llm_primary": LLMSearchEngine(engine_id="llm_primary", db_provider=self._db_provider),
            "gp_classic": GeneticProgrammingEngine(engine_id="gp_classic"),
            "mcts_guided": MCTSSearchEngine(engine_id="mcts_guided"),
            "rl_alphagen": RLAlphaGenEngine(engine_id="rl_alphagen"),
            "rule_seed": RuleSeedEngine(engine_id="rule_seed"),
        }

    def register_engine(self, engine: SearchEngine):
        """注册自定义引擎。"""
        self._engines[engine.engine_id] = engine

    @staticmethod
    def _is_cpu_bound_engine(engine: SearchEngine) -> bool:
        return str(getattr(engine, "engine_id", "") or "") in {"gp_classic", "mcts_guided", "rl_alphagen"}

    @staticmethod
    def _run_engine_in_worker_thread(engine: SearchEngine, context: Any, budget: SearchBudget, control: SearchRunControl | None = None) -> list[FactorCandidate]:
        control = control or SearchRunControl(max(0.0, float(budget.max_time_sec)))
        result_box: dict[str, Any] = {}
        error_box: dict[str, BaseException] = {}
        loop_box: dict[str, Any] = {}

        async def _generate():
            loop_box["loop"] = asyncio.get_running_loop()
            loop_box["task"] = asyncio.current_task()
            token = active_search_control.set(control)
            try:
                return await engine.generate(context, budget)
            finally:
                active_search_control.reset(token)

        def _target() -> None:
            try:
                result_box["result"] = asyncio.run(_generate())
            except BaseException as exc:  # noqa: BLE001 - surfaced to scheduler for uniform degradation
                error_box["error"] = exc

        worker = threading.Thread(target=_target, name=f"factor-engine-{engine.engine_id}")
        worker.start()
        while worker.is_alive() and not control.cancelled.is_set() and control.remaining() > 0:
            worker.join(timeout=min(0.05, control.remaining()))
        if worker.is_alive():
            control.stop()
            loop = loop_box.get("loop")
            task = loop_box.get("task")
            if loop is not None and task is not None:
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:  # Worker finished while cancellation was queued.
                    pass
            # Never release shared engine/context state while work still runs.
            # Synchronous calls stop at their next cooperative checkpoint.
            worker.join()
        if error_box:
            if isinstance(error_box["error"], asyncio.CancelledError) and control.cancelled.is_set():
                return list(control.candidates.values())[:budget.candidate_count]
            raise error_box["error"]
        result = result_box.get("result")
        return result if isinstance(result, list) else []

    async def search(
        self,
        *,
        context: Any,
        engines: list[str] | None = None,
        candidate_count: int = 30,
    ) -> list[FactorCandidate]:
        """多引擎并行搜索。"""
        budgets = self._allocate_budgets(context, engines, candidate_count)
        self._last_engines_used = list(budgets.keys())
        self._last_runs = {}
        setattr(context, "engine_runs", self._last_runs)

        tasks = []
        for engine_id, budget in budgets.items():
            engine = self._engines.get(engine_id)
            if engine is None:
                continue
            tasks.append(self._run_engine(engine, context, budget))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        all_candidates: list[FactorCandidate] = []
        for result in results:
            if isinstance(result, Exception):
                logger.warning("Engine failed: %s", result)
                continue
            if isinstance(result, list):
                all_candidates.extend(result)

        logger.info(
            "EngineScheduler: %d engines produced %d candidates",
            len(budgets),
            len(all_candidates),
        )
        return all_candidates

    async def _run_engine(
        self,
        engine: SearchEngine,
        context: Any,
        budget: SearchBudget,
    ) -> list[FactorCandidate]:
        """运行单个引擎（带超时保护）。"""
        started = time.monotonic()
        control = SearchRunControl(max(0.0, float(budget.max_time_sec)))
        outcome: dict[str, Any] = {"engine_id": engine.engine_id, "status": "running", "budget_seconds": budget.max_time_sec}
        if not hasattr(self, "_last_runs"):
            self._last_runs = {}
        self._last_runs[engine.engine_id] = outcome
        try:
            if self._is_cpu_bound_engine(engine):
                worker_task = asyncio.create_task(asyncio.to_thread(self._run_engine_in_worker_thread, engine, context, budget, control))
                try:
                    result = await asyncio.shield(worker_task)
                except asyncio.CancelledError:
                    control.stop("search_cancelled")
                    await asyncio.shield(worker_task)
                    raise
            else:
                result = await asyncio.wait_for(engine.generate(context, budget), timeout=budget.max_time_sec)
            outcome.update(status="partial" if control.cancelled.is_set() and result else ("timed_out" if control.cancelled.is_set() else "completed"), candidate_count=len(result), reason=control.stop_reason)
            if not control.cancelled.is_set() and hasattr(engine, "get_status"):
                last_error = engine.get_status().last_error
                if last_error:
                    outcome.update(status="failed", reason=last_error)
            if control.cancelled.is_set():
                for candidate in result:
                    candidate.generation_trace["search_budget"] = {
                        "status": "partial", "reason": control.stop_reason,
                        "quick_evaluated": bool(candidate.quick_evidence),
                    }
            return result
        except (TimeoutError, asyncio.TimeoutError):
            outcome.update(status="timed_out", candidate_count=0, reason="search_time_budget_exhausted")
            logger.warning("Engine %s timed out after %.1fs", engine.engine_id, budget.max_time_sec)
            return []
        except asyncio.CancelledError:
            outcome.update(status="cancelled", reason="search_cancelled")
            raise
        except Exception as exc:
            outcome.update(status="failed", candidate_count=0, reason=f"{type(exc).__name__}: {exc}")
            logger.warning("Engine %s failed: %s", engine.engine_id, exc)
            return []
        finally:
            outcome["elapsed_seconds"] = round(time.monotonic() - started, 4)
            outcome["budget_overrun_seconds"] = round(max(0.0, outcome["elapsed_seconds"] - budget.max_time_sec), 4)

    def _allocate_budgets(
        self,
        context: Any,
        engines: list[str] | None,
        total_count: int,
    ) -> dict[str, SearchBudget]:
        """分配搜索预算。"""
        available = list(engines or self._engines.keys())
        available = [eid for eid in available if eid in self._engines]

        if not available:
            return {}

        pool_size = getattr(context, "active_pool_size", 0)
        decay_rate = getattr(context, "pool_decay_rate", 0.0)

        # 根据状态分配权重
        if pool_size < 50:
            # 探索期
            weights = {"llm_primary": 0.25, "gp_classic": 0.25, "mcts_guided": 0.20, "rl_alphagen": 0.15, "rule_seed": 0.15}
        elif decay_rate > 0.3:
            # 衰减期
            weights = {"llm_primary": 0.20, "gp_classic": 0.25, "mcts_guided": 0.25, "rl_alphagen": 0.20, "rule_seed": 0.10}
        else:
            # 稳定期
            weights = {"gp_classic": 0.25, "rl_alphagen": 0.25, "mcts_guided": 0.20, "llm_primary": 0.15, "rule_seed": 0.15}

        weights = self._apply_quality_feedback(weights)
        if engines:
            selected_total = sum(float(weights.get(engine_id, 0.0)) for engine_id in available)
            if selected_total > 0.0:
                weights = {
                    engine_id: float(weights.get(engine_id, 0.0)) / selected_total
                    for engine_id in available
                }
            else:
                weights = {engine_id: 1.0 / len(available) for engine_id in available}

        budgets = {}
        # 不同引擎运行特征不同：LLM 走远端 + 沙箱编译，GP/MCTS/RL 是本地 CPU 进化，
        # rule_seed 直接出种子。给慢引擎更宽时间窗，避免 60s 一刀切把 LLM 全砍掉。
        max_time_by_engine = {
            "llm_primary": 180.0,
            "gp_classic": 120.0,
            "mcts_guided": 90.0,
            "rl_alphagen": 90.0,
            "rule_seed": 30.0,
        }
        for engine_id in available:
            weight = weights.get(engine_id, 1.0 / len(available))
            count = max(3, int(total_count * weight))
            budgets[engine_id] = SearchBudget(
                candidate_count=count,
                max_time_sec=max_time_by_engine.get(engine_id, 60.0),
            )

        return budgets

    def _apply_quality_feedback(self, weights: dict[str, float]) -> dict[str, float]:
        adjusted = dict(weights)
        for engine_id in self._quality_feedback:
            stats = self._feedback_totals(engine_id)
            raw = max(1, int(stats.get("raw", 0)))
            accepted_rate = float(stats.get("accepted", 0)) / raw
            validated_rate = float(stats.get("validated", 0)) / raw
            if engine_id in {"mcts_guided", "rl_alphagen"} and accepted_rate <= 0.0 and raw >= 10:
                adjusted[engine_id] = adjusted.get(engine_id, 0.0) * 0.5
            elif accepted_rate >= 0.10 or validated_rate >= 0.20:
                adjusted[engine_id] = adjusted.get(engine_id, 0.0) * 1.2
        total = sum(max(0.0, value) for value in adjusted.values())
        if total <= 0:
            return weights
        return {key: max(0.0, value) / total for key, value in adjusted.items()}

    def record_quality_feedback(
        self,
        raw: list[FactorCandidate],
        validated: list[FactorCandidate],
        admitted: list[dict[str, Any]],
    ) -> None:
        run_stats: dict[str, dict[str, int]] = {}
        for candidate in raw or []:
            engine = str(getattr(candidate, "generation_engine", "") or "unknown")
            bucket = run_stats.setdefault(
                engine, {"raw": 0, "validated": 0, "accepted": 0, "promoted": 0}
            )
            bucket["raw"] += 1
        for candidate in validated or []:
            engine = str(getattr(candidate, "generation_engine", "") or "unknown")
            bucket = run_stats.setdefault(
                engine, {"raw": 0, "validated": 0, "accepted": 0, "promoted": 0}
            )
            bucket["validated"] += 1
        for item in admitted or []:
            record = dict((item or {}).get("record") or {})
            engine = str(record.get("generation_engine") or "unknown")
            bucket = run_stats.setdefault(
                engine, {"raw": 0, "validated": 0, "accepted": 0, "promoted": 0}
            )
            bucket["accepted"] += 1
            validation_summary = dict(record.get("validation_summary") or {})
            if validation_summary.get("quality_status") == "promoted":
                bucket["promoted"] += 1
        for engine, stats in run_stats.items():
            self._quality_feedback.setdefault(engine, deque(maxlen=20)).append(stats)

    def _feedback_totals(self, engine_id: str) -> dict[str, int]:
        totals = {"raw": 0, "validated": 0, "accepted": 0, "promoted": 0}
        for stats in self._quality_feedback.get(engine_id, deque()):
            for key in totals:
                totals[key] += int(stats.get(key, 0) or 0)
        return totals

    def restore_quality_feedback(self, runs: list[dict[str, Any]]) -> None:
        """Restore persisted per-cycle statistics in oldest-to-newest order.

        Replace, rather than append, so refreshing context does not count a
        previously observed run twice.
        """
        restored: dict[str, deque[dict[str, int]]] = {}
        for run in runs:
            for engine, values in run.items():
                if not isinstance(values, dict):
                    continue
                stats = {
                    key: max(0, int(values.get(key, 0) or 0))
                    for key in ("raw", "validated", "accepted", "promoted")
                }
                restored.setdefault(str(engine), deque(maxlen=20)).append(stats)
        self._quality_feedback = restored

    def status(self) -> dict[str, Any]:
        """所有引擎状态。"""
        engine_status = {
            engine_id: engine.get_status().to_dict()
            for engine_id, engine in self._engines.items()
        }
        return {
            "engines": engine_status,
            "last_runs": dict(getattr(self, "_last_runs", {})),
            "quality_feedback": {
                engine_id: {
                    **self._feedback_totals(engine_id),
                    "window_size": len(history),
                }
                for engine_id, history in self._quality_feedback.items()
            },
        }
