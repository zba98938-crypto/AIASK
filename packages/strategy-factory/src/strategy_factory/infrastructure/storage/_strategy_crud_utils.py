"""Strategy status and row conversions."""

from typing import Any, Optional


class _StrategyCrudUtilsMixin:
    @staticmethod
    def _normalize_strategy_statuses(status: Any) -> Optional[list[str]]:
        if status is None:
            return None
        raw_values = status if isinstance(status, (list, tuple, set)) else str(status).split(",")
        normalized: list[str] = []
        for item in raw_values:
            token = str(item or "").strip().lower()
            if not token:
                continue
            if token in {"all", "*"}:
                return None
            if token == "published":
                token = "listed"
            if token not in normalized:
                normalized.append(token)
        return normalized or None

    @staticmethod
    def _resolve_vector_index_name(payload: dict) -> str:
        meta = dict(payload.get('metadata') or {})
        return str(payload.get('index_name') or meta.get('index_name') or 'strategy_behavior')

    def _decode_strategy_row(self, row: dict) -> dict:
        result = dict(row)
        result["params"] = self._decode_json_field(result.get("params"), {})
        result["factor_weights"] = self._decode_json_field(result.get("factor_weights"), {})
        result["tags"] = self._decode_json_field(result.get("tags"), result.get("tags") or [])
        return result
