from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, List, Optional

from aiask_quant_core.storage.sqlite.repository import storage_keywords
from aiask_quant_core.storage.sqlite.strategy_factory_json_budget import (
    bounded_json_text,
    strategy_json_field_max_bytes,
)
from strategy_factory.contracts.dispatch_receipt import RUN_RECEIPT_FIELDS

logger = logging.getLogger(__name__)


class _WritesMixin:
    @classmethod
    def _summarize_large_factory_run_field(
        cls,
        field_name: str,
        value: Any,
        *,
        size_bytes: int,
    ) -> dict[str, Any]:
        payload = dict(value) if isinstance(value, dict) else {}
        summary: dict[str, Any] = {
            "storage_mode": "inline_fallback_summary",
            "field_name": str(field_name or "unknown"),
            "truncated": True,
            "original_size_bytes": int(size_bytes),
        }
        if not payload:
            return summary
        summary["top_level_keys"] = sorted(str(key) for key in payload.keys())[:80]

        if field_name == "stages":
            summary["stage_count"] = len(payload)
            summary["stage_names"] = [str(key) for key in list(payload.keys())[:20]]
            for stage_name, stage_payload in payload.items():
                summary[str(stage_name)] = cls._summarize_factory_stage_payload(
                    str(stage_name),
                    stage_payload,
                )
            return summary

        if field_name == "snapshot_summary":
            summary.update(
                cls._compact_mapping(
                    payload,
                    keys=(
                        "date",
                        "fear_greed",
                        "fear_greed_index",
                        "fg_level",
                        "listed_count",
                        "incubating_count",
                        "degraded",
                        "completion_ratio",
                        "failure_reason_count",
                    ),
                )
            )
            missing_sources = cls._preview_plain_list(payload.get("missing_sources"), limit=12)
            if missing_sources:
                summary["missing_sources"] = missing_sources
            factor_research = dict(payload.get("factor_research") or {})
            if factor_research:
                factor_summary = dict(factor_research.get("summary") or {})
                active_candidate_pool = dict(factor_research.get("active_candidate_pool") or {})
                factor_research_summary: dict[str, Any] = {}
                if factor_summary:
                    factor_research_summary["summary"] = cls._summarize_scalar_mapping(
                        factor_summary,
                        limit=40,
                    )
                if active_candidate_pool:
                    compact_pool = cls._compact_mapping(
                        active_candidate_pool,
                        keys=("count", "family_count"),
                    )
                    top_candidates = list(active_candidate_pool.get("top_candidates") or [])
                    if top_candidates:
                        compact_pool["top_candidates"] = [
                            cls._compact_mapping(
                                dict(item or {}),
                                keys=("name", "family", "priority", "score", "source"),
                            )
                            for item in top_candidates[:10]
                        ]
                        compact_pool["top_candidate_count"] = len(top_candidates)
                    if compact_pool:
                        factor_research_summary["active_candidate_pool"] = compact_pool
                source_chain = cls._preview_plain_list(factor_research.get("source_chain"), limit=10)
                if source_chain:
                    factor_research_summary["source_chain"] = source_chain
                if factor_research.get("degraded") not in (None, "", [], {}):
                    factor_research_summary["degraded"] = bool(factor_research.get("degraded"))
                if factor_research_summary:
                    summary["factor_research"] = factor_research_summary
            return summary

        if field_name == "summary":
            for key, item in payload.items():
                if isinstance(item, (str, int, float, bool)) or item is None:
                    summary[key] = item
                    continue
                if key == "autonomy_task_briefs":
                    values = list(item or [])
                    summary["autonomy_task_briefs"] = [
                        cls._compact_mapping(
                            dict(entry or {}),
                            keys=(
                                "task_id",
                                "task_source",
                                "opportunity_type",
                                "candidate_family",
                                "factor_name",
                                "generation_limit",
                                "generated_count",
                            ),
                        )
                        for entry in values[:20]
                    ]
                    summary["autonomy_task_brief_count"] = len(values)
                    continue
                if isinstance(item, dict):
                    nested = cls._summarize_scalar_mapping(item, limit=40)
                    if nested:
                        summary[key] = nested
                    continue
                if isinstance(item, list):
                    preview = cls._preview_plain_list(item, limit=20)
                    if preview:
                        summary[key] = preview
                    summary[f"{key}_count"] = len(item)
            return summary

        return summary

    @classmethod
    def _encode_factory_run_json(cls, field_name: str, value: Any) -> str:
        receipt = {}
        limit = cls._factory_run_field_max_bytes(field_name)
        if field_name == "summary" and isinstance(value, dict):
            limit = min(limit, strategy_json_field_max_bytes())
            receipt = {key: value[key] for key in RUN_RECEIPT_FIELDS if key in value}
        value = cls._scrub_storage_json(value or {})
        if receipt:
            # Null counts and complete target lists are evidence, even when empty.
            value.update(receipt)
        encoded = json.dumps(value or {}, ensure_ascii=False, default=str)
        size_bytes = len(encoded.encode("utf-8"))
        if size_bytes <= limit:
            return encoded
        if str(field_name or "").strip().lower() == "stages":
            compacted, changed = cls._compact_factory_run_stages_to_fit(
                value,
                max_bytes=limit,
            )
            if changed:
                compacted_json = json.dumps(compacted, ensure_ascii=False, default=str)
                compacted_size = len(compacted_json.encode("utf-8"))
                if compacted_size <= limit:
                    logger.info(
                        "strategy_factory_runs.%s compacted inline (%s bytes -> %s bytes, limit=%s)",
                        field_name,
                        size_bytes,
                        compacted_size,
                        limit,
                    )
                    return compacted_json
        logger.warning(
            "strategy_factory_runs.%s exceeds soft limit (%s bytes > %s bytes); storing fallback summary instead",
            field_name,
            size_bytes,
            limit,
        )
        fallback = cls._summarize_large_factory_run_field(
            field_name,
            value,
            size_bytes=size_bytes,
        )
        fallback.update(receipt)
        fallback_json = json.dumps(fallback, ensure_ascii=False, default=str)
        if len(fallback_json.encode("utf-8")) <= limit:
            return fallback_json
        minimal = {
            "storage_mode": "inline_fallback_summary",
            "field_name": str(field_name or "unknown"),
            "truncated": True,
            "original_size_bytes": int(size_bytes),
            "fallback_truncated": True,
            "top_level_keys": sorted(str(key) for key in list((value or {}).keys())[:80]),
            **receipt,
        }
        encoded = json.dumps(minimal, ensure_ascii=False, default=str)
        if len(encoded.encode("utf-8")) > limit:
            minimal.pop("top_level_keys")
            encoded = json.dumps(minimal, ensure_ascii=False, default=str)
            if len(encoded.encode("utf-8")) > limit:
                raise ValueError("factory_receipt_over_budget")
        return encoded

    @classmethod
    def _summarize_large_generation_experiment_field(
        cls,
        field_name: str,
        value: Any,
        *,
        size_bytes: int,
    ) -> dict[str, Any]:
        payload = dict(value) if isinstance(value, dict) else {}
        summary: dict[str, Any] = {
            "storage_mode": "inline_fallback_summary",
            "field_name": str(field_name or "unknown"),
            "truncated": True,
            "original_size_bytes": int(size_bytes),
        }
        if not payload:
            return summary
        summary["top_level_keys"] = sorted(str(key) for key in payload.keys())[:50]

        scalar_preview = {
            key: payload.get(key)
            for key in list(payload.keys())[:20]
            if isinstance(payload.get(key), (str, int, float, bool)) or payload.get(key) is None
        }
        if scalar_preview:
            summary["scalar_preview"] = scalar_preview

        if field_name == "parameters":
            summary["parameter_keys"] = sorted(str(key) for key in payload.keys())[:50]
            target_symbols = cls._preview_plain_list(payload.get("target_symbols"), limit=12)
            if target_symbols:
                summary["target_symbols"] = target_symbols
            return summary

        if field_name == "strategy_spec":
            for key in ("strategy_type", "name", "description"):
                if payload.get(key) not in (None, "", [], {}):
                    summary[key] = payload.get(key)
            tags = cls._preview_plain_list(payload.get("tags"), limit=12)
            if tags:
                summary["tags"] = tags
            target_symbols = cls._preview_plain_list(payload.get("target_symbols"), limit=12)
            if target_symbols:
                summary["target_symbols"] = target_symbols
            research_task = dict(payload.get("research_task") or {})
            if research_task:
                summary["research_task"] = {
                    key: research_task.get(key)
                    for key in (
                        "task_id",
                        "task_key",
                        "task_source",
                        "theme_code",
                        "event_id",
                        "candidate_family",
                        "factor_name",
                    )
                    if research_task.get(key) not in (None, "", [], {})
                }
            event_context = dict(payload.get("event_context") or {})
            if event_context:
                summary["event_context"] = {
                    key: event_context.get(key)
                    for key in (
                        "task_source",
                        "event_id",
                        "theme_code",
                        "event_type",
                        "candidate_family",
                        "factor_name",
                    )
                    if event_context.get(key) not in (None, "", [], {})
                }
            return summary

        if field_name == "evaluation":
            for key in ("source", "task_run_id"):
                if payload.get(key) not in (None, "", [], {}):
                    summary[key] = payload.get(key)
            committee_review = dict(payload.get("committee_review") or {})
            if committee_review:
                summary["committee_review"] = {
                    key: committee_review.get(key)
                    for key in ("decision", "final_score", "rank", "review_rank", "is_champion")
                    if committee_review.get(key) not in (None, "", [], {})
                }
            submission_result = dict(payload.get("submission_result") or {})
            if submission_result:
                summary["submission_result"] = {
                    key: submission_result.get(key)
                    for key in ("passed", "duplicate", "reason_code", "strategy_id")
                    if submission_result.get(key) not in (None, "", [], {})
                }
            return summary

        if field_name == "result":
            for key in (
                "status",
                "strategy_id",
                "passed",
                "duplicate",
                "reason_code",
                "admission_stage",
                "submission_lane",
                "research_candidate_ready",
                "incubation_candidate_ready",
                "live_candidate_ready",
            ):
                if payload.get(key) not in (None, "", [], {}):
                    summary[key] = payload.get(key)
            return summary

        return summary

    @classmethod
    def _encode_generation_experiment_json(cls, field_name: str, value: Any) -> str:
        limit = cls._generation_experiment_field_max_bytes()
        return bounded_json_text(
            f"strategy_generation_experiments.{field_name}",
            value or {},
            max_bytes=limit,
        )

    @classmethod
    def _summarize_large_task_run_result(cls, result: Any, *, size_bytes: int) -> dict:
        payload = dict(result) if isinstance(result, dict) else {}
        summary = {
            "storage_mode": "inline_fallback_summary",
            "truncated": True,
            "original_size_bytes": int(size_bytes),
        }
        if payload:
            summary["top_level_keys"] = sorted(str(key) for key in payload.keys())[:50]
            for key in (
                "task_run_id",
                "status",
                "source",
                "snapshot_date",
                "generated_count",
                "reviewed_count",
                "rejected_count",
            ):
                value = payload.get(key)
                if value not in (None, "", [], {}):
                    summary[key] = value
            artifact = payload.get("full_result_artifact")
            if isinstance(artifact, dict) and artifact:
                summary["full_result_artifact"] = {
                    key: artifact.get(key)
                    for key in ("artifact_id", "path", "format", "size_bytes")
                    if artifact.get(key) not in (None, "", [], {})
                }
            lifecycle = payload.get("lifecycle")
            if isinstance(lifecycle, dict) and lifecycle:
                summary["lifecycle"] = {
                    key: lifecycle.get(key)
                    for key in (
                        "state",
                        "current_phase",
                        "failed_phase",
                        "terminal_phase",
                        "phase_status_counts",
                    )
                    if lifecycle.get(key) not in (None, "", [], {})
                }
        return summary

    @classmethod
    def _encode_task_run_result_json(cls, result: Optional[dict]) -> Optional[str]:
        if result is None:
            return None
        limit = cls._task_run_result_max_bytes()
        return bounded_json_text(
            "strategy_task_runs.result",
            result or {},
            max_bytes=limit,
        )

    # ------------------------------------------------------------------
    # generation experiments
    # ------------------------------------------------------------------

    def _decode_generation_experiment(self, row: dict) -> dict:
        result = dict(row)
        for key in ("parameters", "strategy_spec", "evaluation", "result"):
            result[key] = self._decode_json_field(result.get(key), {})
        return result

    @storage_keywords(payload="experiment")
    async def save_strategy_generation_experiment(self, experiment: dict) -> dict:
        payload = dict(experiment or {})
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO strategy_generation_experiments
                    (experiment_id, strategy_id, parent_strategy_id, generated_strategy_id, task_run_id,
                     source, generator_type, optimizer_type, status, hypothesis,
                     prompt, parameters, strategy_spec, evaluation, result, parent_experiment_id,
                     artifact_id, created_at, updated_at)
                VALUES ($1, $2, $3, $4, $5,
                        $6, $7, $8, $9, $10,
                        $11, $12, $13, $14, $15, $16,
                        $17, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT (experiment_id) DO UPDATE SET
                    strategy_id = EXCLUDED.strategy_id,
                    parent_strategy_id = EXCLUDED.parent_strategy_id,
                    generated_strategy_id = EXCLUDED.generated_strategy_id,
                    task_run_id = EXCLUDED.task_run_id,
                    source = EXCLUDED.source,
                    generator_type = EXCLUDED.generator_type,
                    optimizer_type = EXCLUDED.optimizer_type,
                    status = EXCLUDED.status,
                    hypothesis = EXCLUDED.hypothesis,
                    prompt = EXCLUDED.prompt,
                    parameters = EXCLUDED.parameters,
                    strategy_spec = EXCLUDED.strategy_spec,
                    evaluation = EXCLUDED.evaluation,
                    result = EXCLUDED.result,
                    parent_experiment_id = EXCLUDED.parent_experiment_id,
                    artifact_id = EXCLUDED.artifact_id,
                    updated_at = CURRENT_TIMESTAMP
                RETURNING *
                """,
                str(payload.get("experiment_id") or ""),
                payload.get("strategy_id"),
                payload.get("parent_strategy_id"),
                payload.get("generated_strategy_id"),
                payload.get("task_run_id"),
                str(payload.get("source") or "unknown"),
                str(payload.get("generator_type") or "rule"),
                payload.get("optimizer_type"),
                str(payload.get("status") or "draft"),
                payload.get("hypothesis"),
                payload.get("prompt"),
                self._encode_generation_experiment_json("parameters", payload.get("parameters") or {}),
                self._encode_generation_experiment_json("strategy_spec", payload.get("strategy_spec") or {}),
                self._encode_generation_experiment_json("evaluation", payload.get("evaluation") or {}),
                self._encode_generation_experiment_json("result", payload.get("result") or {}),
                payload.get("parent_experiment_id"),
                payload.get("artifact_id"),
            )
        return self._decode_generation_experiment(dict(row))

    async def get_strategy_generation_experiment(self, experiment_id: str) -> Optional[dict]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM strategy_generation_experiments
                WHERE experiment_id = $1
                LIMIT 1
                """,
                experiment_id,
            )
        if not row:
            return None
        return self._decode_generation_experiment(dict(row))

    async def list_strategy_generation_experiments(
        self,
        strategy_id: Optional[str] = None,
        parent_strategy_id: Optional[str] = None,
        generated_strategy_id: Optional[str] = None,
        task_run_id: Optional[int] = None,
        status: Optional[str] = None,
        source: Optional[str] = None,
        limit: int = 20,
    ) -> List[dict]:
        async with self.acquire() as conn:
            sql = "SELECT * FROM strategy_generation_experiments WHERE 1=1"
            params: list = []
            idx = 1
            if strategy_id:
                sql += f" AND (strategy_id = ${idx} OR parent_strategy_id = ${idx} OR generated_strategy_id = ${idx})"
                params.append(strategy_id)
                idx += 1
            if parent_strategy_id:
                sql += f" AND parent_strategy_id = ${idx}"
                params.append(parent_strategy_id)
                idx += 1
            if generated_strategy_id:
                sql += f" AND generated_strategy_id = ${idx}"
                params.append(generated_strategy_id)
                idx += 1
            if task_run_id is not None:
                sql += f" AND task_run_id = ${idx}"
                params.append(int(task_run_id))
                idx += 1
            if status:
                sql += f" AND status = ${idx}"
                params.append(status)
                idx += 1
            if source:
                sql += f" AND source = ${idx}"
                params.append(source)
                idx += 1
            sql += f" ORDER BY created_at DESC LIMIT ${idx}"
            params.append(max(1, min(int(limit or 20), 200)))
            rows = await conn.fetch(sql, *params)
        return [self._decode_generation_experiment(dict(row)) for row in rows]

    # ------------------------------------------------------------------
    # task runs
    # ------------------------------------------------------------------

    def _decode_task_run(self, row: dict) -> dict:
        result = dict(row)
        result["payload"] = self._decode_json_field(result.get("payload"), {})
        result["result"] = self._decode_json_field(result.get("result"), {})
        return result

    @storage_keywords(payload="run")
    async def save_strategy_task_run(self, run: dict) -> dict:
        payload = dict(run or {})
        started_at = self._coerce_timestamp(payload.get("started_at"))
        completed_at = self._coerce_timestamp(payload.get("completed_at"))
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO strategy_task_runs
                    (strategy_id, task_name, task_scope, task_key, status, trace_id, payload, result, error, started_at, completed_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, COALESCE($10, CURRENT_TIMESTAMP), $11)
                RETURNING *
                """,
                payload.get("strategy_id"),
                str(payload.get("task_name") or "unknown"),
                payload.get("task_scope"),
                payload.get("task_key"),
                str(payload.get("status") or "running"),
                payload.get("trace_id"),
                bounded_json_text(
                    "strategy_task_runs.payload",
                    payload.get("payload") or {},
                    max_bytes=strategy_json_field_max_bytes(),
                ),
                self._encode_task_run_result_json(payload.get("result") or {}),
                payload.get("error"),
                started_at,
                completed_at,
            )
        return self._decode_task_run(dict(row))

    @storage_keywords(task_run_id="run_id")
    async def update_strategy_task_run(
        self,
        run_id: int,
        status: Optional[str] = None,
        result: Optional[dict] = None,
        error: Optional[str] = None,
        completed_at=None,
    ) -> Optional[dict]:
        completed_at_value = self._coerce_timestamp(completed_at)
        result_json = self._encode_task_run_result_json(result)
        sql = """
            UPDATE strategy_task_runs
            SET status = COALESCE($2, status),
                result = CASE WHEN $3 IS NULL THEN result ELSE $3 END,
                error = COALESCE($4, error),
                completed_at = COALESCE($5, completed_at, CURRENT_TIMESTAMP)
            WHERE id = $1
            RETURNING *
            """
        for attempt in range(3):
            try:
                async with self.acquire() as conn:
                    row = await conn.fetchrow(
                        sql,
                        int(run_id),
                        status,
                        result_json,
                        error,
                        completed_at_value,
                    )
                if not row:
                    return None
                return self._decode_task_run(dict(row))
            except asyncio.TimeoutError:
                if attempt >= 2:
                    raise
                await asyncio.sleep(1.0 * (attempt + 1))
            except Exception:
                raise

    @staticmethod
    def _task_run_age_seconds(started_at: Any, now: datetime) -> Optional[float]:
        """Return the age of a task run in seconds, or ``None`` if unparseable.

        ``started_at`` is written either by ``CURRENT_TIMESTAMP`` (``YYYY-MM-DD
        HH:MM:SS``, which SQLite evaluates in UTC) or by a caller passing an
        ISO-8601 string with an offset. Both appear in the same column, so the
        comparison cannot be left to SQL string ordering: a naive timestamp is
        read as UTC, which is what ``CURRENT_TIMESTAMP`` means.
        """

        raw = str(started_at or "").strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as _swallowed:
            logger.warning("strategy_factory/infrastructure/storage/strategy_ai_repos/writes.py:591: swallowed %s and continued: %s", type(_swallowed).__name__, _swallowed)
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return (now - parsed).total_seconds()

    async def reclaim_stale_strategy_task_runs(
        self,
        max_age_seconds: int = 21600,
        task_name: Optional[str] = None,
    ) -> List[dict]:
        """Close runs still marked ``running`` that cannot still be running.

        A run whose process died mid-cycle never reaches its finaliser, so the
        row stays ``running`` forever. Fifteen ``strategy_runtime_cycle`` rows
        sat in that state from 2026-07-16 onward, which meant "running" no
        longer distinguished an active cycle from a crashed one — the state was
        unreadable, not merely stale.

        Reclaimed rows are marked ``timed_out``, never ``completed``: the work
        outcome is unknown, and ``timed_out`` is the honest word for that. An
        operator reading the row afterwards can tell "this was reclaimed after
        N seconds" from "this finished".
        """

        cutoff = max(60, int(max_age_seconds or 0))
        now = datetime.now(timezone.utc)
        async with self.acquire() as conn:
            sql = "SELECT id, started_at FROM strategy_task_runs WHERE status = 'running'"
            params: list = []
            if task_name:
                sql += " AND task_name = $1"
                params.append(str(task_name))
            rows = await conn.fetch(sql, *params)

            stale_ids = [
                int(row["id"])
                for row in rows
                if (age := self._task_run_age_seconds(row["started_at"], now)) is not None
                and age > cutoff
            ]
            if not stale_ids:
                return []

            reason = f"reclaimed: still running after more than {cutoff}s with no finaliser"
            await conn.execute(
                """
                UPDATE strategy_task_runs
                SET status = 'timed_out',
                    completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP),
                    error = COALESCE(error, $2)
                WHERE id = ANY($1) AND status = 'running'
                """,
                stale_ids,
                reason,
            )
            reclaimed = await conn.fetch(
                "SELECT * FROM strategy_task_runs WHERE id = ANY($1) ORDER BY id",
                stale_ids,
            )
        return [self._decode_task_run(dict(row)) for row in reclaimed]

    async def list_strategy_task_runs(
        self,
        strategy_id: Optional[str] = None,
        task_name: Optional[str] = None,
        task_scope: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
    ) -> List[dict]:
        async with self.acquire() as conn:
            sql = "SELECT * FROM strategy_task_runs WHERE 1=1"
            params: list = []
            idx = 1
            if strategy_id:
                sql += f" AND strategy_id = ${idx}"
                params.append(strategy_id)
                idx += 1
            if task_name:
                sql += f" AND task_name = ${idx}"
                params.append(task_name)
                idx += 1
            if task_scope:
                sql += f" AND task_scope = ${idx}"
                params.append(task_scope)
                idx += 1
            if status:
                sql += f" AND status = ${idx}"
                params.append(status)
                idx += 1
            sql += f" ORDER BY started_at DESC LIMIT ${idx}"
            params.append(max(1, min(int(limit or 20), 500)))
            rows = await conn.fetch(sql, *params)
        return [self._decode_task_run(dict(row)) for row in rows]

    # ------------------------------------------------------------------
    # factory runs
    # ------------------------------------------------------------------

    def _decode_factory_run(self, row: dict) -> dict:
        result = dict(row)
        for key in ("summary", "stages", "snapshot_summary", "artifact_refs", "parity_result"):
            result[key] = self._decode_json_field(result.get(key), {})
        if not isinstance(result.get("artifact_refs"), list):
            result["artifact_refs"] = []
        return result
