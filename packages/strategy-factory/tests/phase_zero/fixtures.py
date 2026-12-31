"""Synthetic inputs only. No runtime, network, database, or wall clock."""

from datetime import datetime, date, timezone


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("timestamp requires offset")
    return dt.astimezone(timezone.utc)


def world():
    def quote(price, volume=10000, adjustment=1):
        return dict(
            open=price,
            close=price,
            high=price,
            low=price,
            volume=volume,
            adjustment=adjustment,
        )

    def event(uid, publisher, minute, revision=1, withdrawn=False):
        return dict(
            uid=uid,
            publisher=publisher,
            available=f"2026-12-31T{minute}:00+08:00",
            revision=revision,
            withdrawn=withdrawn,
            symbols=["000001", "000002"],
        )

    def order(key, status, filled=0):
        return dict(
            order_id=key,
            code="600000",
            shares=100,
            price=9.80,
            direction="buy",
            status=status,
            filled=filled,
            fill_id=f"fill-{key}" if filled else None,
            fee=5 if filled else None,
        )

    return dict(
        cutoff="2026-12-31T17:00:00+08:00",
        exchange="XSHG",
        quotes=dict(
            normal=quote(10),
            halt=quote(10, 0),
            up=quote(11),
            down=quote(9),
            adjusted=quote(5, adjustment=2),
            missing=None,
        ),
        events=[
            event("A", "source1", "16:00"),
            event("A", "source1", "16:00"),
            event("B", "source1", "16:10"),
            event("C", "source2", "17:05"),
            event("A", "source1", "17:10", 2, True),
            event("B", "source1", "17:15", 2),
        ],
        factors=dict(
            positive=0.04,
            negative=-0.04,
            zero=0.0,
            unknown=None,
            duplicate=0.04,
            exposure=[("small", 1), ("small", 1), ("large", -1)],
        ),
        account=dict(
            cash=10000, available=9000, frozen=1000, positions={"600000": 100}
        ),
        orders=[
            order("o1", "pending"),
            order("o2", "partial", 50),
            order("o3", "cancelled"),
            order("o4", "rejected"),
            order("o5", "filled", 100),
            order("o5", "filled", 100),
        ],
        calendars={
            "v1": ["2026-12-31", "2027-01-04", "2027-01-05"],
            "v2": ["2026-12-31", "2027-01-05"],
        },
    )


def visible(data, cutoff):
    as_of = instant(cutoff)
    latest = {}
    for e in data["events"]:
        if instant(e["available"]) <= as_of:
            key = e["uid"]
            if key not in latest or latest[key]["revision"] < e["revision"]:
                latest[key] = e
    return [e for e in latest.values() if not e["withdrawn"]]


def next_session(data, day, version):
    start = date.fromisoformat(day)
    return next(
        (d for d in data["calendars"][version] if date.fromisoformat(d) > start), None
    )
