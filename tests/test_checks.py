"""The self-check (engine.checks): each guardrail quiet on a sound book, and speaking up when it's broken."""

from __future__ import annotations

import datetime as dt
import random

from flowprint_engine import GPM, Book, Use
from flowprint_engine.checks import moved_share, self_check
from flowprint_engine.fixtures import Part

T0 = 946684800.0  # 2000-01-01 00:00 UTC
METER = "sensor.washer_water"


def uses(n, gpm, secs, seed, at=0.0, gap=3600):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        flow = gpm * GPM * rng.uniform(0.96, 1.04)
        dur = secs * rng.uniform(0.92, 1.08)
        start = T0 + at + i * gap
        out.append(Use(start=start, end=start + dur, flow=flow, peak=flow, volume=flow * dur / 60))
    return out


def house():
    """A sound book: a kitchen faucet, a hall bath toilet, and a washer that counts its own water, all kept."""
    book = Book()
    book.inventory = {"Kitchen": {"faucet": 1}, "Hall Bath": {"toilet": 1, "faucet": 1}, "Laundry Room": {"appliance": 1}}
    for u in uses(40, 0.6, 30, 1):
        book.add(u, {"room": "Kitchen", "rooms": "Kitchen"})
    for u in uses(20, 3.0, 32, 2, at=1800):
        book.add(u, {"room": "Hall Bath", "rooms": "Hall Bath"})
    for u in uses(10, 2.3, 56, 3, at=900, gap=7200):
        book.add(u, {METER: "on"})
    book.regroup()
    names = {"faucet": "Kitchen Faucet", "toilet": "Hall Bath Toilet"}
    for f in list(book.fixtures.values()):
        if any(r.context.get(METER) == "on" for r in book.uses_of(f.id)):
            book.rename(f.id, "Laundry")
            book.set_kind(f.id, "appliance")
        else:
            book.rename(f.id, names[f.kind])
    book.meters = {METER}
    book.regroup()
    return book


def now(book):
    return max(r.end for r in book.records)


def fixture(book, name):
    return next(f for f in book.fixtures.values() if f.name == name)


def meter_days(book, scale=1.0):
    days = {}
    for r in book.records:
        if r.context.get(METER) == "on":
            day = dt.datetime.fromtimestamp(r.start, dt.UTC).date().isoformat()
            days[day] = days.get(day, 0.0) + r.volume * scale
    return {METER: days}


def checks(book, **kw):
    return {(f.check, f.severity) for f in self_check(book, now(book), **kw)}


def test_a_sound_book_has_nothing_to_say():
    book = house()
    assert self_check(book, now(book), meter_days=meter_days(book), moved_share=0.02) == []


def test_an_appliance_that_lost_what_its_meter_counted_is_a_problem():
    """The house, 2026-11-30: 0.2.26's reread left the washer with 28 of its 228 uses, the rest in the faucets."""
    book = house()
    laundry, faucet = fixture(book, "Laundry"), fixture(book, "Kitchen Faucet")
    for r in book.uses_of(laundry.id)[:-2]:
        r.fixture = faucet.id
    found = self_check(book, now(book), meter_days=meter_days(book))
    assert any(f.check == "meter" and f.severity == "problem" and "meter counted" in f.text for f in found), found
    assert any(f.check == "room" and "shaped like a flush" in f.text for f in found)  # (the fills, at the sink)


def test_a_day_the_appliance_holds_far_from_what_its_meter_counted_is_a_problem():
    book = house()
    assert ("meter", "problem") in checks(book, meter_days=meter_days(book, scale=2.0))
    assert checks(book, meter_days=meter_days(book, scale=1.1)) == set()


def test_a_faucet_holding_a_flush_is_a_problem():
    book = house()
    faucet = fixture(book, "Kitchen Faucet")
    flush = book.add(uses(1, 3.0, 32, 4, at=10**6)[0], {})
    flush.fixture = faucet.id
    assert ("faucet", "problem") in checks(book)


def test_an_appliance_holding_water_from_while_it_was_off_is_a_problem():
    book = house()
    book.appliances = {"sensor.dishwasher_power": "Dishwasher"}
    dw = book.add(uses(1, 0.07, 230, 5, at=10**6)[0], {"sensor.dishwasher_power": "on"})
    dish = book.taught(dw.id, name="Dishwasher", kind="appliance")
    assert "appliance" not in {c for c, _ in checks(book)}
    late = book.add(uses(1, 0.07, 230, 6, at=10**6 + 9000)[0], {"sensor.dishwasher_power": "off"})
    late.fixture = dish.id
    assert ("appliance", "problem") in checks(book)


def test_a_toilet_in_a_room_with_none_and_flushes_at_a_sink_with_no_toilet():
    book = house()
    book.inventory["Hall Bath"] = {"faucet": 1}
    assert ("room", "problem") in checks(book)
    book = house()
    book.inventory["Kid Bath"] = {"faucet": 1}
    rec = book.add(uses(1, 0.6, 30, 7, at=10**6)[0], {"room": "Kid Bath", "rooms": "Kid Bath"})
    sink = book.taught(rec.id, name="Kid Bath Faucet", kind="faucet")
    for u in uses(6, 2.0, 40, 8, at=10**6 + 600):  # (at a fast faucet's flow: the faucet cap lets them in)
        r = book.add(u, {"room": "Kid Bath", "rooms": "Kid Bath"})
        r.fixture = sink.id
    assert ("room", "watch") in checks(book)


def test_a_sprawling_fixture_a_restless_regroup_and_loose_water_are_worth_a_look():
    book = house()
    faucet = fixture(book, "Kitchen Faucet")
    faucet.parts += [Part((faucet.parts[0].center[0] + i, faucet.parts[0].center[1])) for i in range(1, 30)]
    found = checks(book, moved_share=0.3)
    assert ("sprawl", "watch") in found and ("unstable", "watch") in found
    book = house()
    for u in uses(20, 9.0, 600, 9, at=10**6 - 86400 * 2):  # (a hose: no kept fixture)
        book.add(u, {})
    assert ("unsorted", "watch") in checks(book)


def test_a_leaks_top_ups_leaving_for_top_ups_are_not_a_restless_regroup():
    """The house, 2026-12-02: the night marked a day's 150 top-ups, and they read as 25% of the uses moved."""
    book = house()
    faucet = fixture(book, "Kitchen Faucet")
    before = {r.id: r.fixture for r in book.records}
    mine = book.uses_of(faucet.id)
    for r in mine[:20]:  # (the night's marking: a leak's top-ups, no fixture's)
        r.context["refill"] = "on"
        r.fixture = None
    assert moved_share(book, before) == 0
    mine[20].fixture = None  # (one the regroup itself moved)
    assert moved_share(book, before) == 1 / len(before)
    assert moved_share(book, {}) is None
