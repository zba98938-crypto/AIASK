"""Safe radar schedules, scans, delivery and per-channel audit records."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from ...numeric import bounded_float, bounded_int
from .common import _dependency_missing, _execution_failed


STOCK_RADAR_SCHEDULE_JOB_NAME = "AIASK Stock Radar Safe Daily Scan"


def _bool_param(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on", "enabled"}:
            return True
        if normalized in {"0", "false", "no", "n", "off", "disabled"}:
            return False
    return bool(value)


def _stock_radar_run_params(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": str(payload.get("mode") or "run_once"),
        "days": bounded_int(payload.get("days"), default=3, minimum=1, maximum=30),
        "limit": bounded_int(payload.get("limit"), default=80, minimum=1, maximum=500),
        "stock_codes": payload.get("stock_codes") or payload.get("codes"),
        "allow_network": _bool_param(payload.get("allow_network"), default=False),
        "allow_llm": _bool_param(payload.get("allow_llm"), default=False),
        "embed": _bool_param(payload.get("embed"), default=False),
        "parse_pdf": _bool_param(payload.get("parse_pdf"), default=True),
        "include_rss": _bool_param(payload.get("include_rss"), default=True),
        "ingest_market_text": _bool_param(payload.get("ingest_market_text"), default=True),
    }


def _stock_radar_schedule_prompt(run_params: dict[str, Any]) -> str:
    return (
        "Run the AIASK stock radar once using the approved safe schedule payload. "
        f"Parameters: days={run_params.get('days')}, limit={run_params.get('limit')}, "
        f"allow_network={run_params.get('allow_network')}, allow_llm={run_params.get('allow_llm')}, "
        f"parse_pdf={run_params.get('parse_pdf')}, ingest_market_text={run_params.get('ingest_market_text')}. "
        "Persist the radar run and digest through Agent-owned facades. "
        "Do not include buy, sell, position sizing, or live trading instructions."
    )


def _find_stock_radar_job(store: Any) -> dict[str, Any] | None:
    for job in store.list():
        payload = dict(job.get("payload") or {})
        if payload.get("stock_radar") is True and payload.get("action") == "run_once":
            return job
        if str(job.get("name") or "") == STOCK_RADAR_SCHEDULE_JOB_NAME:
            return job
    return None


def _schedule_stock_radar_update(payload: dict[str, Any]) -> dict[str, Any]:
    from ...scheduler import AgentJobStore

    store = AgentJobStore()
    schedule_raw = str(payload.get("schedule") or "").strip()
    schedule_value = None if schedule_raw.lower() in {"", "manual", "none", "off"} else schedule_raw
    interval_seconds = payload.get("interval_seconds")
    if interval_seconds is not None:
        interval_seconds = bounded_int(interval_seconds, default=86400, minimum=60, maximum=604800)
    enabled = _bool_param(payload.get("enabled"), default=bool(schedule_value or interval_seconds))
    if enabled and not schedule_value and not interval_seconds:
        interval_seconds = 86400
    delete_requested = _bool_param(payload.get("delete") or payload.get("remove"), default=False) or schedule_raw.lower() in {"delete", "remove"}
    existing = _find_stock_radar_job(store)
    if delete_requested:
        deleted = bool(existing and store.delete(str(existing.get("job_id") or "")))
        return {
            "success": True,
            "data": {
                "object": "stock_radar.schedule_update",
                "status": "deleted" if deleted else "not_found",
                "deleted": deleted,
                "job_id": existing.get("job_id") if existing else None,
                "preview": False,
                "auto_push": False,
                "source_chain": ["ActionIntent", "aiask_agent.scheduler"],
            },
            "error": None,
            "meta": {"side_effect": {"level": "stateful", "target": "agent_jobs"}},
        }

    run_params = _stock_radar_run_params(payload)
    job_payload = {
        "stock_radar": True,
        "action": "run_once",
        "run_params": run_params,
        "source": "stock_radar.schedule_update",
        "no_trade_instructions": True,
        "auto_push": False,
    }
    prompt = _stock_radar_schedule_prompt(run_params)
    if existing:
        job = store.update(
            str(existing.get("job_id") or ""),
            name=STOCK_RADAR_SCHEDULE_JOB_NAME,
            prompt=prompt,
            schedule=schedule_value,
            interval_seconds=interval_seconds,
            toolset="finance_safe",
            enabled=enabled,
            payload=job_payload,
        )
        status = "updated" if enabled else "disabled"
    else:
        job = store.create(
            name=STOCK_RADAR_SCHEDULE_JOB_NAME,
            prompt=prompt,
            schedule=schedule_value,
            interval_seconds=interval_seconds,
            toolset="finance_safe",
            enabled=enabled,
            payload=job_payload,
        )
        status = "scheduled" if enabled else "disabled"
    return {
        "success": True,
        "data": {
            "object": "stock_radar.schedule_update",
            "status": status,
            "job": job,
            "job_id": job.get("job_id") if isinstance(job, dict) else None,
            "schedule": schedule_value,
            "interval_seconds": interval_seconds,
            "enabled": enabled,
            "preview": False,
            "auto_push": False,
            "source_chain": ["ActionIntent", "aiask_agent.scheduler"],
        },
        "error": None,
        "meta": {"side_effect": {"level": "stateful", "target": "agent_jobs"}},
    }


async def _record_gateway_delivery_log(db: Any, payload: dict[str, Any], data: dict[str, Any], delivery: dict[str, Any]) -> dict[str, Any] | None:
    recorder = getattr(db, "save_stock_radar_push_log", None)
    if not callable(recorder):
        return None
    push_logs = list(data.get("push_logs") or [])
    first_log = next((item for item in push_logs if isinstance(item, dict)), {})
    channels = data.get("channels") or payload.get("channels") or []
    if isinstance(channels, str):
        channels = [item.strip() for item in channels.split(",") if item.strip()]
    targets = payload.get("targets") if isinstance(payload.get("targets"), dict) else {}
    channel = str(delivery.get("channel") or "")
    target = payload.get("target")
    if target is None:
        target = targets.get(channel)
    try:
        return await recorder(
            {
                "run_id": payload.get("run_id") or first_log.get("run_id"),
                "channel": channel,
                "platform": delivery.get("platform") or channel,
                "target": target,
                "status": "delivered" if delivery.get("ok") else "failed",
                "message_preview": payload.get("message") or data.get("message_preview"),
                "candidate_count": bounded_int(first_log.get("candidate_count") or data.get("candidate_count"), default=0, minimum=0),
                "error": None if delivery.get("ok") else delivery.get("error") or delivery.get("status"),
                "sent_at": datetime.now(timezone.utc).isoformat() if delivery.get("ok") else None,
                "metadata": {
                    "dry_run": False,
                    "gateway_delivery": delivery,
                    "gateway_message_id": delivery.get("message_id"),
                    "no_trade_instructions": True,
                    "upstream_push_log_ids": [item.get("push_id") for item in push_logs if isinstance(item, dict) and item.get("push_id")],
                },
            }
        )
    except Exception as exc:
        return {
            "status": "failed",
            "error": str(exc),
            "error_type": type(exc).__name__,
            "channel": channel,
        }


async def _deliver_stock_radar_digest(db: Any, payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    if payload.get("dry_run", True) or result.get("success") is False:
        return result
    channels = data.get("channels") or payload.get("channels") or ["wecom", "telegram"]
    if isinstance(channels, str):
        channels = [item.strip() for item in channels.split(",") if item.strip()]
    message = str(payload.get("message") or data.get("message_preview") or "").strip()
    if not message:
        return {
            **result,
            "data": {**data, "gateway_status": "blocked_empty_message", "gateway_deliveries": []},
            "success": False,
            "error": "stock radar digest message is empty",
            "error_code": "STOCK_RADAR_GATEWAY_MESSAGE_EMPTY",
        }
    try:
        from ...gateway import DeliveryRouter, GatewayChannelDirectoryStore, GatewayMessageStore
        from ...paths import default_state_db_path

        state_path = default_state_db_path()
        router = DeliveryRouter(
            messages=GatewayMessageStore(state_path),
            directory=GatewayChannelDirectoryStore(state_path),
        )
        deliveries: list[dict[str, Any]] = []
        for channel in list(channels or []):
            target = payload.get("target")
            targets = payload.get("targets") if isinstance(payload.get("targets"), dict) else {}
            if target is None:
                target = targets.get(str(channel))
            try:
                routed = await router.send(
                    platform=str(channel),
                    target=str(target or ""),
                    message=message,
                    thread_id=payload.get("thread_id"),
                    session_id=payload.get("session_id"),
                    user_id=payload.get("user_id"),
                )
                adapter = routed.get("adapter") if isinstance(routed, dict) else {}
                deliveries.append(
                    {
                        "channel": channel,
                        "status": adapter.get("status") if isinstance(adapter, dict) else "unknown",
                        "ok": bool(adapter.get("ok")) if isinstance(adapter, dict) else False,
                        "message_id": (routed.get("message") or {}).get("message_id") if isinstance(routed, dict) and isinstance(routed.get("message"), dict) else None,
                        "configured": adapter.get("configured") if isinstance(adapter, dict) else None,
                        "platform": (routed.get("platform") or {}).get("name") if isinstance(routed, dict) and isinstance(routed.get("platform"), dict) else str(channel),
                    }
                )
            except Exception as exc:
                deliveries.append(
                    {
                        "channel": channel,
                        "status": "failed",
                        "ok": False,
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                    }
                )
        ok_count = sum(1 for item in deliveries if item.get("ok"))
        audit_logs = [item for delivery in deliveries if (item := await _record_gateway_delivery_log(db, payload, data, delivery)) is not None]
        gateway_status = "delivered" if ok_count == len(deliveries) and deliveries else "partial_or_failed"
        return {
            **result,
            "success": bool(result.get("success") and ok_count == len(deliveries) and deliveries),
            "data": {
                **data,
                "gateway_status": gateway_status,
                "gateway_deliveries": deliveries,
                "gateway_delivered_count": ok_count,
                "gateway_push_logs": audit_logs,
            },
            "error": None if ok_count == len(deliveries) and deliveries else "one or more gateway deliveries failed or are unconfigured",
            "error_code": None if ok_count == len(deliveries) and deliveries else "STOCK_RADAR_GATEWAY_DELIVERY_FAILED",
        }
    except Exception as exc:
        return {
            **result,
            "success": False,
            "data": {**data, "gateway_status": "failed", "gateway_deliveries": []},
            "error": str(exc),
            "error_code": "STOCK_RADAR_GATEWAY_DELIVERY_FAILED",
        }


async def _execute_stock_radar(action: str, params: dict[str, Any]) -> dict[str, Any]:
    if action == "schedule_update":
        try:
            return _schedule_stock_radar_update(dict(params or {}))
        except Exception as exc:
            return _execution_failed(exc, action=action, dependency="stock_radar")

    try:
        from akshare_mcp.storage import get_db
        from akshare_mcp.services.stock_radar import (
            push_stock_radar_digest,
            run_stock_radar,
        )
    except ModuleNotFoundError as exc:
        return _dependency_missing(exc, dependency="stock_radar")

    try:
        payload = dict(params or {})
        timeout = bounded_float(
            payload.pop("_timeout_seconds", 300 if action == "run_once" else 60),
            default=300.0 if action == "run_once" else 60.0,
            minimum=1.0,
            maximum=3600.0,
        )
        db = get_db()
        await db.initialize()
        if action == "run_once":
            result = await asyncio.wait_for(
                run_stock_radar(
                    db,
                    mode=str(payload.get("mode") or "run_once"),
                    days=payload.get("days", 3),
                    limit=payload.get("limit", 80),
                    stock_codes=payload.get("stock_codes") or payload.get("codes"),
                    allow_network=payload.get("allow_network", False),
                    allow_llm=payload.get("allow_llm", False),
                    embed=payload.get("embed", False),
                    parse_pdf=payload.get("parse_pdf", True),
                    include_rss=payload.get("include_rss", True),
                    ingest_market_text=payload.get("ingest_market_text", True),
                ),
                timeout=timeout,
            )
        elif action == "push_digest":
            payload.setdefault("dry_run", True)
            result = await asyncio.wait_for(push_stock_radar_digest(db, payload), timeout=timeout)
            result = await _deliver_stock_radar_digest(db, payload, result if isinstance(result, dict) else {"success": True, "data": result, "error": None})
        else:
            raise ValueError(f"unsupported stock radar action: {action}")
        return result if isinstance(result, dict) else {"success": True, "data": result, "error": None}
    except Exception as exc:
        return _execution_failed(exc, action=action, dependency="stock_radar")
