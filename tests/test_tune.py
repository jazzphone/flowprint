"""Flowprint tunes its own numbers within its checks (engine.tune)."""

from __future__ import annotations

import random

import flowprint_engine.tune as tuning
from flowprint_engine import GPM, Book, Use
from flowprint_engine.hints import FILL, FILL_LPM, FILL_S

T0 = 946684800.0
DW = "sensor.dishwasher_power"


def uses(n, gpm, secs, seed, at=0.0, gap=3600):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        flow = gpm * GPM * rng.uniform(0.94, 1.06)
        dur = secs * rng.uniform(0.85, 1.15)
        start = T0 + at + i * gap
        out.append(Use(start=start, end=start + dur, flow=flow, peak=flow, volume=flow * dur / 60))
    return out


def house(fills=14):
    """A kitchen faucet, and a dishwasher whose fills (0.6 gal/min, about 70 s) its power found."""
    book = Book()
    for u in uses(40, 0.4, 25, 1):
        book.add(u, {"room": "Kitchen", "rooms": "Kitchen"})
    book.regroup()
    (faucet,) = book.fixtures.values()
    book.rename(faucet.id, "Kitchen Faucet")
    first = book.add(uses(1, 0.6, 70, 2, at=10**6)[0], {DW: "on", FILL: DW})
    dish = book.taught(first.id, name="Dishwasher", kind="appliance")
    book.appliances = {DW: "Dishwasher"}
    for u in uses(fills - 1, 0.6, 70, 3, at=10**6 + 900):
        book.add(u, {DW: "on", FILL: DW})
    return book, dish


def test_a_fill_shape_is_proposed_from_the_appliances_own_fills_and_kept_when_no_check_is_worse():
    book, dish = house()
    assert all(r.fixture == dish.id for r in book.records if r.context.get(FILL))
    (key, ((flows, secs), n)), = tuning.propose_fills(book).items()
    assert key == DW and n == 14
    assert 0.45 * GPM < flows[0] < 0.55 * GPM and 0.65 * GPM < flows[1] < 0.8 * GPM  # (0.6 gal/min, a fifth wider)
    assert 45 < secs[0] < 60 and 80 < secs[1] < 105
    (t,) = tuning.tune(book, {}, max(r.end for r in book.records))
    assert t.kept and t.before == (FILL_LPM, FILL_S) and t.after == (flows, secs)
    assert tuning.tune(book, {DW: t.after}, max(r.end for r in book.records)) == []  # (nothing new to try)


def test_too_few_fills_propose_nothing_and_the_limits_hold():
    book, _ = house(fills=5)
    assert tuning.propose_fills(book) == {}
    book, _ = house()
    for r in book.records:
        if r.context.get(FILL):
            r.end = r.start + 2000  # (absurdly long "fills")
            r.volume = 0.6 * GPM * 2000 / 60
    ((_flows, secs), _), = tuning.propose_fills(book).values()
    assert secs[1] == tuning.FILL_LIMITS[1][1]


def test_a_proposal_that_makes_a_check_worse_is_not_kept(monkeypatch):
    book, _ = house()
    calls = []

    def problems(b, now, meter_days, timezone):
        calls.append(b)
        return set() if len(calls) == 1 else {("meter", "the washer lost its water")}

    monkeypatch.setattr(tuning, "_problems", problems)
    (t,) = tuning.tune(book, {}, max(r.end for r in book.records))
    assert not t.kept and t.why == "the washer lost its water"
