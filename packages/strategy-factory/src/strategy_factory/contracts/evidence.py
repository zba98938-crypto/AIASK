"""Portable evidence records. Unknown legacy fields never constitute a binding."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def canonical(data):
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def digest(data):
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def token(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


@dataclass(frozen=True, slots=True)
class FactoryIdentity:
    run_id: str
    dispatch_id: str
    task_id: str
    candidate_id: str
    strategy_version_id: str
    trial_id: str
    trial_family: str
    column_id: str
    execution_version: str
    calendar_version: str

    def __post_init__(self):
        for key, value in self.to_dict().items():
            if not token(value):
                raise ValueError(f"invalid_{key}")

    def to_dict(self):
        return asdict(self)


KEYS = tuple(f.name for f in fields(FactoryIdentity))


def identity_view(*records):
    """Project explicit fields only. Conflicting declarations cannot be merged."""
    values, conflicts = {}, set()
    sources = []
    for record in records:
        if isinstance(record, Mapping):
            nested = record.get("identity")
            if isinstance(nested, Mapping):
                sources.append(nested.get("fields"))
                if nested.get("status") == "blocked":
                    inherited = nested.get("conflicts")
                    conflicts.update(
                        [k for k in inherited if k in KEYS] or ["identity"]
                        if isinstance(inherited, list)
                        else ["identity"]
                    )
            sources.append(record)
    for record in sources:
        if not isinstance(record, Mapping):
            continue
        for key in KEYS:
            value = record.get(key)
            if value is None or value == "":
                continue
            if not token(value) or (key in values and values[key] != value):
                conflicts.add(key)
            else:
                values[key] = value
    missing = [key for key in KEYS if key not in values]
    return {
        "status": "blocked" if conflicts else "unknown" if missing else "bound",
        "fields": values,
        "missing": missing,
        "conflicts": sorted(conflicts),
    }


def instant(value):
    if (
        not isinstance(value, str)
        or len(value) < 16
        or value[10] not in "T "
        or value[13] != ":"
    ):
        raise ValueError("timestamp_requires_minutes")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("timestamp_requires_offset")
    return parsed.astimezone(timezone.utc)


def measurement(value, *, source, missing_reason=None):
    if not token(source):
        raise ValueError("measurement_source_required")
    if value is None:
        if missing_reason not in (
            "not_available",
            "not_due",
            "source_failed",
            "not_measured",
            "not_applicable",
            "invalid",
        ):
            raise ValueError("missing_reason_required")
    elif (
        missing_reason is not None
        or type(value) not in (int, float)
        or not math.isfinite(value)
    ):
        raise ValueError("invalid_measurement")
    return {
        "source": source,
        "value": value,
        "missing_reason": missing_reason,
        "status": "missing" if value is None else "measured",
    }


@dataclass(frozen=True, slots=True, init=False)
class FactoryEvidence:
    """Keep the canonical bytes independent of mutable provider objects."""

    identity: FactoryIdentity
    evidence_id: str
    _record: str

    @classmethod
    def capture(
        cls,
        identity,
        *,
        source,
        evidence_type,
        payload,
        source_at,
        available_at,
        observed_at,
        as_of,
        exchange,
        timezone_name,
        sessions,
        calendar_version,
    ):
        if (
            not isinstance(identity, FactoryIdentity)
            or calendar_version != identity.calendar_version
        ):
            raise ValueError("calendar_version_mismatch")
        if not all(token(v) for v in (exchange, source, evidence_type, timezone_name)):
            raise ValueError("incomplete_source")
        if (
            not isinstance(payload, dict)
            or not payload
            or json.loads(canonical(payload)) != payload
        ):
            raise ValueError("invalid_payload")
        try:
            if (
                exchange in {"XSHG", "XSHE", "XBSE", "SSE", "SZSE", "BSE"}
                and timezone_name != "Asia/Shanghai"
            ):
                raise ValueError("exchange_timezone_mismatch")
            zone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone_unknown") from exc
        origin, available, observed, cutoff = map(
            instant, (source_at, available_at, observed_at, as_of)
        )
        if not origin <= available <= observed <= cutoff:
            raise ValueError("evidence_time_order")
        local = cutoff.astimezone(zone)
        day = local.date().isoformat()
        if (
            not isinstance(sessions, (set, frozenset, tuple, list))
            or day not in sessions
        ):
            raise ValueError("session_unavailable")
        row = dict(
            identity.to_dict(),
            source=source,
            evidence_type=evidence_type,
            payload=payload,
            payload_hash=digest(payload),
            source_at=origin.isoformat(),
            available_at=available.isoformat(),
            observed_at=observed.isoformat(),
            as_of=cutoff.isoformat(),
            local_as_of=local.isoformat(),
            exchange=exchange,
            timezone_name=timezone_name,
            trading_day=day,
            status="bound",
            schema_version=1,
        )
        instance = object.__new__(cls)
        object.__setattr__(instance, "identity", identity)
        object.__setattr__(instance, "evidence_id", digest(row))
        object.__setattr__(instance, "_record", canonical(row))
        return instance

    def to_dict(self):
        return {**json.loads(self._record), "evidence_id": self.evidence_id}
