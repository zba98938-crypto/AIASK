import socket
import sqlite3
import pytest
from . import fixtures


def test_isolation(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("external I/O")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    a, b = fixtures.world(), fixtures.world()
    assert a == b
    a["orders"][0]["shares"] = 200
    a["account"]["positions"].clear()
    assert b["orders"][0]["shares"] == 100 and b["account"]["positions"]
    assert fixtures.world() == b


def test_market():
    w = fixtures.world()
    assert w["quotes"]["missing"] is None
    assert w["quotes"]["halt"]["volume"] == 0
    assert w["quotes"]["up"]["low"] == 11 and w["quotes"]["down"]["high"] == 9
    assert w["quotes"]["adjusted"]["adjustment"] == 2
    assert w["account"]["cash"] == w["account"]["available"] + w["account"]["frozen"]
    assert {o["status"] for o in w["orders"]} == {
        "pending",
        "partial",
        "cancelled",
        "rejected",
        "filled",
    }
    assert w["orders"][-1]["fill_id"] == w["orders"][-2]["fill_id"]


def test_events():
    w = fixtures.world()
    assert [e["uid"] for e in fixtures.visible(w, w["cutoff"])] == ["A", "B"]
    assert [e["uid"] for e in fixtures.visible(w, "2027-01-04T09:00:00Z")] == ["B", "C"]
    with pytest.raises(ValueError):
        fixtures.visible(w, "2026-12-31T17:00")


def test_factor_calendar():
    w = fixtures.world()
    assert w["factors"]["zero"] == 0 and w["factors"]["unknown"] is None
    assert w["factors"]["negative"] < 0 < w["factors"]["positive"]
    assert w["factors"]["duplicate"] == w["factors"]["positive"]
    assert fixtures.next_session(w, "2026-12-31", "v1") == "2027-01-04"
    assert fixtures.next_session(w, "2026-12-31", "v2") == "2027-01-05"
    assert fixtures.next_session(w, "2027-01-05", "v1") is None
    with pytest.raises(KeyError):
        fixtures.next_session(w, "2026-12-31", "unknown")
