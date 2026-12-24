from __future__ import annotations

import asyncio
from datetime import date

from akshare_mcp.storage import SQLiteAdapter


def test_daily_snapshot_roundtrip_preserves_parameter_distribution_fields(initialized_db):
    adapter = SQLiteAdapter(initialized_db)
    db = adapter.factory
    snapshot_date = date(2026, 4, 22)

    asyncio.run(
        db.save_daily_snapshot(
            snapshot_date,
            {
                "fear_greed_index": 61,
                "summary": {"loaded_stock_count": 5505},
                "parameter_distribution_samples": [
                    {"strategy_id": "s1", "grade": "A", "score": 0.91},
                    {"strategy_id": "s2", "grade": "B", "score": 0.72},
                ],
                "parameter_distribution_summary": {
                    "sample_count": 2,
                    "quality_query_error_count": 1,
                    "signal_query_error_count": 0,
                    "query_concurrency": 6,
                },
            },
        )
    )

    snapshot = asyncio.run(db.get_daily_snapshot(snapshot_date))
    asyncio.run(adapter.close())

    assert snapshot is not None
    assert snapshot["fear_greed_index"] == 61
    assert snapshot["parameter_distribution_summary"]["sample_count"] == 2
    assert snapshot["parameter_distribution_summary"]["quality_query_error_count"] == 1
    assert snapshot["parameter_distribution_summary"]["query_concurrency"] == 6
    assert len(snapshot["parameter_distribution_samples"]) == 2
    assert snapshot["parameter_distribution_samples"][0]["strategy_id"] == "s1"
    assert snapshot["summary"]["loaded_stock_count"] == 5505

