"""Cross-sectional IC must remain attributable to the universe that produced it."""
from datetime import date

import pytest

from akshare_mcp import storage
from akshare_mcp.services import factor_scheduler
from akshare_mcp.services.market_data_sync import daily
from akshare_mcp.tools.managers import quant_mgr_scheduler
from akshare_mcp.tools.managers.quant_mgr_classic import handle_batch_compute_factors
from akshare_mcp.tools.managers.quant_mgr_replay import handle_factor_ic_history
from aiask_quant_core.storage.sqlite import SQLiteAdapter
from strategy_factory.api.trading_calendar import previous_verified_sessions


END = date(2026, 10, 16)
CODES = [f"600{i:03d}" for i in range(13)]


def _ok(data, **kwargs):
    return data


def _fail(message, **kwargs):
    pytest.fail(str(message))


async def _batch(db, codes, **options):
    return await handle_batch_compute_factors(
        kw={"codes": codes, "factors": ["momentum"], "ic_horizons": [5], **options},
        ok=_ok, fail=_fail, get_db_fn=lambda: db,
    )


async def _series(db, name):
    return await handle_factor_ic_history(
        kw={"factor_name": name, "period": "5"}, ok=_ok, fail=_fail, get_db_fn=lambda: db,
    )


async def _seed(db, codes=CODES):
    await db.initialize()
    days = list(reversed(previous_verified_sessions(END, 130))) + [END]
    for i, code in enumerate(codes):
        bars = []
        for j, day in enumerate(days):
            price = 10 + (1 + i) * j * 0.01 + j * j * 0.0001
            bars.append({"date": day.isoformat(), "open": price, "close": price,
                         "high": price + 0.1, "low": price - 0.1,
                         "volume": 100000, "amount": price * 100000})
        await db.save_klines(code, bars)
    await db.save_factor_ic("momentum", "5", END, 0.0, -0.2, 101)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["batch", "daily_sync", "scheduler_override"])
async def test_scoped_ic_preserves_scheduled_history_after_reopen(tmp_path, monkeypatch, entry):
    path = tmp_path / "history.sqlite"
    db = SQLiteAdapter(path)
    monkeypatch.setattr(storage, "get_db", lambda: db)
    monkeypatch.setenv("FACTOR_LLM_ENABLED", "0")
    monkeypatch.delenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED", raising=False)
    try:
        await _seed(db)
        original = await _series(db, "momentum")
        assert original["history"][0]["stock_count"] == 101
        if entry == "batch":
            # A caller cannot select the scheduler's namespace through manager kwargs.
            data = await _batch(db, CODES, ic_history_source="scheduler")
        elif entry == "daily_sync":
            report = await daily.compute_factor_ic(CODES, ["momentum"])
            assert report["success"]
            data = report["data"]
        else:
            scheduler = factor_scheduler.FactorScheduler()
            quant_mgr_scheduler._apply_scheduler_overrides(
                scheduler, {"codes": CODES, "factors": ["momentum"], "batch_size": 4},
            )
            report = await scheduler.run_once()
            data = report["stages"]["batch_compute"]["historical_ic"]
        sample = data["ic"]["horizon_5"]["momentum"]
        assert sample["sample_size"] == len(CODES)
    finally:
        await db.close()
    reopened = SQLiteAdapter(path)
    try:
        await reopened.initialize()
        assert await _series(reopened, "momentum") == original
        name = data["ic_history_names"]["momentum"]
        assert data["ic_history_source"] == entry
        assert name != "momentum"
        result = await _series(reopened, name)
        assert result["count"] == 1
        row = result["history"][0]
        assert row["stock_count"] == len(CODES)
        assert row["ic_value"] == pytest.approx(sample["ic"])
        assert row["rank_ic"] == pytest.approx(sample["rank_ic"])
        if entry == "scheduler_override":
            assert quant_mgr_scheduler._result_summary(report)["ic_history_names"] == data["ic_history_names"]
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_history_identity_tracks_effective_set_source_and_neutralization(tmp_path, monkeypatch):
    db = SQLiteAdapter(tmp_path / "identity.sqlite")
    monkeypatch.setattr(storage, "get_db", lambda: db)
    monkeypatch.delenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED", raising=False)
    try:
        await _seed(db)
        a = await _batch(db, CODES, max_codes=12)
        b = await _batch(db, [*reversed(CODES[:12]), CODES[0]])
        c = await _batch(db, CODES[1:])
        d = (await daily.compute_factor_ic(CODES[:12], ["momentum"]))["data"]
        monkeypatch.setenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED", "1")
        e = await _batch(db, CODES[:12], persist=False)
        first, same, other, daily_name, neutral = [
            item["ic_history_names"]["momentum"] for item in (a, b, c, d, e)
        ]
        assert first == same
        assert len({first, other, daily_name, neutral}) == 4
        for name in (first, other, daily_name):
            assert (await _series(db, name))["count"] == 1
        assert (await _series(db, neutral))["count"] == 0
        assert (await _series(db, "momentum"))["history"][0]["stock_count"] == 101
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario, source, count", [
    ("dynamic", "scheduler", 103),
    ("fallback", "scheduler_fallback", 13),
    ("neutral", "scheduler", 103),
    ("batch_error", "scheduler_partial", 100),
    ("read_error", "scheduler_partial", 102),
    ("historical_input_error", "scheduler_partial", 102),
])
async def test_scheduler_only_updates_reference_for_complete_raw_market_run(
    tmp_path, monkeypatch, scenario, source, count,
):
    from akshare_mcp.services.factors import batch

    path = tmp_path / "scheduler.sqlite"
    db = SQLiteAdapter(path)
    monkeypatch.setattr(storage, "get_db", lambda: db)
    monkeypatch.setenv("FACTOR_LLM_ENABLED", "0")
    monkeypatch.delenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED", raising=False)
    codes = CODES if scenario == "fallback" else [f"600{i:03d}" for i in range(103)]
    scheduler = factor_scheduler.FactorScheduler(factors=["momentum"], batch_size=100)
    if scenario == "fallback":
        scheduler.universe = CODES
    elif scenario == "neutral":
        monkeypatch.setenv("STRATEGY_FACTORY_BATCH_IC_NEUTRALIZE_ENABLED", "1")
    elif scenario == "batch_error":
        compute = scheduler._compute_factor_batch

        async def compute_or_fail(db, batch_codes, collector):
            if codes[-1] in batch_codes:
                raise OSError("batch unavailable")
            return await compute(db, batch_codes, collector)

        monkeypatch.setattr(scheduler, "_compute_factor_batch", compute_or_fail)
    elif scenario == "read_error":
        get_klines = db.get_klines

        async def read_or_fail(code, **kwargs):
            if code == codes[-1]:
                raise OSError("price history unavailable")
            return await get_klines(code, **kwargs)

        monkeypatch.setattr(db, "get_klines", read_or_fail)
    elif scenario == "historical_input_error":
        measure = batch._measure_at_close

        async def measure_or_fail(db, code, closes, day, factors, **kwargs):
            if code == codes[-1] and day < END:
                raise OSError("historical factor input unavailable")
            return await measure(db, code, closes, day, factors, **kwargs)

        monkeypatch.setattr(batch, "_measure_at_close", measure_or_fail)

    try:
        await _seed(db, codes)
        if scenario != "fallback":
            async with db.acquire() as conn:
                await conn.executemany(
                    "INSERT INTO stocks(stock_code, stock_name) VALUES ($1, $2)",
                    [(code, code) for code in codes],
                )
        original = await _series(db, "momentum")
        report = await scheduler.run_once()
        info = report["stages"]["batch_compute"]["historical_ic"]
        assert info["ic"]["horizon_5"]["momentum"]["sample_size"] == count
    finally:
        await db.close()

    reopened = SQLiteAdapter(path)
    try:
        await reopened.initialize()
        series = await _series(reopened, "momentum")
        name = info["ic_history_names"]["momentum"]
        if scenario == "dynamic":
            assert name == "momentum"
            assert series["history"][0]["stock_count"] == count
        else:
            assert series == original
            assert name != "momentum"
            assert (await _series(reopened, name))["history"][0]["stock_count"] == count
        assert info["ic_history_source"] == source
    finally:
        await reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [{"codes": CODES[:2]}, {"max_codes": 2}])
async def test_synchronous_overrides_never_mutate_resident_scheduler(monkeypatch, scope):
    resident = factor_scheduler.FactorScheduler(universe=list(CODES), factors=["quality"], batch_size=7)
    monkeypatch.setattr(factor_scheduler, "get_factor_scheduler", lambda: resident)
    seen = []

    async def interrupted(self):
        seen.append((list(self.universe), list(self.factors), self.batch_size))
        raise RuntimeError("interrupted")

    monkeypatch.setattr(factor_scheduler.FactorScheduler, "run_once", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        await quant_mgr_scheduler.handle_scheduler_run_now(
            kw={"run_async": False, **scope, "factors": ["momentum"], "batch_size": 1}, ok=_ok,
        )
    assert seen == [(CODES[:2], ["momentum"], 1)]
    assert (resident.universe, resident.factors, resident.batch_size) == (CODES, ["quality"], 7)
    assert not getattr(resident, "_skip_dynamic_universe", False)
