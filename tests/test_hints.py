"""Hints: rooms and appliances in a use's context, and what the book makes of them."""

from __future__ import annotations

import random

import pytest
from flowprint_engine import GPM, ApplianceHint, Book, FixtureError, Hints, HumidityHint, RoomHint, Timeline, Use
from flowprint_engine.hints import ACTIVE_S, is_on

T0 = 946684800.0  # 2000-01-01


def tl(*changes):
    t = Timeline()
    for at, state in changes:
        t.add(T0 + at, state)
    return t


HINTS = Hints(
    rooms=[RoomHint("binary_sensor.hall_motion", "Hall Bath"), RoomHint("light.hall", "Hall Bath"),
           RoomHint("binary_sensor.primary_motion", "Primary Bath")],
    appliances=[ApplianceHint("binary_sensor.washer_running", "Washer"),
                ApplianceHint("sensor.dishwasher_power", "Dishwasher", on_above=5.0)],
)


# --- states ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "above", "on"),
    [("on", None, True), ("off", None, False), ("unavailable", None, False), ("running", None, True),
     ("idle", None, False), ("Pause", None, False), ("120.5", 5.0, True), ("1.2", 5.0, False), ("n/a", 5.0, False)],
)
def test_what_counts_as_on(state, above, on):
    assert is_on(state, above) is on


def test_a_timeline_holds_each_state_until_the_next():
    t = tl((0, "off"), (10, "on"), (10, "on"), (50, "off"))
    assert t.state_at(T0 + 5) == "off" and t.state_at(T0 + 20) == "on" and t.state_at(T0 + 60) == "off"
    assert t.state_at(T0 - 1) is None
    assert t.last_onset(T0 + 60) == T0 + 10
    t.prune(T0 + 30)
    assert t.state_at(T0 + 30) == "on"


# --- rooms -----------------------------------------------------------------------------------------------------------


def test_the_room_most_recently_active_is_the_uses():
    lines = {"binary_sensor.hall_motion": tl((0, "on"), (90, "off")),
             "binary_sensor.primary_motion": tl((120, "on"), (200, "off"))}
    assert HINTS.room_at(T0 + 180, lines) == "Primary Bath"
    assert HINTS.room_at(T0 + 100, lines) == "Hall Bath"


def test_activity_just_after_the_start_counts():
    lines = {"binary_sensor.primary_motion": tl((0, "off"), (110, "on"))}
    assert HINTS.room_at(T0 + 100, lines) == "Primary Bath"


def test_activity_long_gone_doesnt_count():
    lines = {"binary_sensor.hall_motion": tl((0, "on"), (60, "off"))}
    assert HINTS.room_at(T0 + 60 + ACTIVE_S + 100, lines) is None


def test_every_room_that_turned_active_lately_is_in_the_context_not_one_left_on():
    lines = {"binary_sensor.hall_motion": tl((0, "on"), (30, "off")), "light.hall": tl((0, "off")),
             "binary_sensor.primary_motion": tl((-200, "on"), (-100, "off"))}
    ctx = HINTS.context(T0 + 60, lines)
    assert ctx["room"] == "Hall Bath" and ctx["rooms"] == "Hall Bath,Primary Bath"
    lines["binary_sensor.primary_motion"] = tl((-3600, "on"))
    assert HINTS.context(T0 + 60, lines)["rooms"] == "Hall Bath"


def test_a_light_left_on_for_hours_counts_least():
    lines = {"light.hall": tl((0, "on")), "binary_sensor.primary_motion": tl((0, "off"))}
    assert HINTS.room_at(T0 + 4 * 3600, lines) == "Hall Bath"
    lines["binary_sensor.primary_motion"] = tl((0, "off"), (4 * 3600 - ACTIVE_S + 60, "on"))
    assert HINTS.room_at(T0 + 4 * 3600, lines) == "Primary Bath"


def test_the_context_has_the_room_and_each_appliance():
    lines = {"binary_sensor.hall_motion": tl((0, "on")), "binary_sensor.washer_running": tl((0, "on")),
             "sensor.dishwasher_power": tl((0, "1.5"))}
    assert HINTS.context(T0 + 30, lines) == {
        "room": "Hall Bath", "rooms": "Hall Bath", "binary_sensor.washer_running": "on",
        "sensor.dishwasher_power": "off",
    }


def test_a_power_sensor_counts_as_on_near_a_run():
    h = ApplianceHint("sensor.dishwasher_power", "Dishwasher", on_above=10.0, within_s=600)
    hints = Hints(appliances=[h])
    lines = {"sensor.dishwasher_power": tl((0, "2"), (100, "950"), (2000, "3"))}
    assert hints.context(T0 + 50, lines)["sensor.dishwasher_power"] == "on"  # filling, before the heat
    assert hints.context(T0 + 2400, lines)["sensor.dishwasher_power"] == "on"  # just after
    assert hints.context(T0 + 3000, lines)["sensor.dishwasher_power"] == "off"
    assert Hints.from_dict(hints.to_dict()) == hints


def test_hints_round_trip():
    assert Hints.from_dict(HINTS.to_dict()) == HINTS


# --- the book --------------------------------------------------------------------------------------------------------


def flush(i, room=None, seed=0, **ctx):
    rng = random.Random(seed * 1000 + i)
    flow = 3.0 * GPM * rng.uniform(0.95, 1.05)
    dur = 32 * rng.uniform(0.9, 1.1)
    start = T0 + seed * 10**6 + i * 3600
    context = dict(ctx)
    if room:
        context["room"] = room
    return Use(start=start, end=start + dur, flow=flow, peak=flow, volume=flow * dur / 60), context


def two_toilets():
    book = Book()
    for i in range(40):
        use, ctx = flush(i, "Hall Bath" if i % 2 else "Primary Bath")
        book.add(use, ctx)
    for i in range(4):
        use, ctx = flush(i, None, seed=1)
        book.add(use, ctx)
    book.regroup()
    return book


def test_two_identical_toilets_are_one_fixture_that_suggests_a_split_by_room():
    book = two_toilets()
    (toilet,) = book.fixtures.values()
    (s,) = book.suggestions(toilet.id)
    assert s.action == "split_by_room" and "Hall Bath" in s.text and "Primary Bath" in s.text


def test_split_by_room_makes_one_named_fixture_per_room_that_keeps_through_a_regroup():
    book = two_toilets()
    (toilet,) = book.fixtures.values()
    a, b = book.split_by_room(toilet.id)
    assert {a.name, b.name} == {"Hall Bath Toilet", "Primary Bath Toilet"} and a.confirmed and b.confirmed
    book.regroup()
    by_name = {f.name: f for f in book.fixtures.values()}
    assert set(by_name) == {"Hall Bath Toilet", "Primary Bath Toilet"}
    for name, room in (("Hall Bath Toilet", "Hall Bath"), ("Primary Bath Toilet", "Primary Bath")):
        assert all(r.context.get("room") in (room, None) for r in book.uses_of(by_name[name].id))


def test_after_a_split_by_room_a_new_flush_goes_to_its_rooms_toilet():
    book = two_toilets()
    (toilet,) = book.fixtures.values()
    book.split_by_room(toilet.id)
    by_name = {f.name: f.id for f in book.fixtures.values()}
    use, ctx = flush(0, "Hall Bath", seed=5)
    assert book.add(use, ctx).fixture == by_name["Hall Bath Toilet"]
    use, ctx = flush(1, "Primary Bath", seed=5)
    assert book.add(use, ctx).fixture == by_name["Primary Bath Toilet"]
    use, ctx = flush(2, None, seed=5)
    assert book.add(use, ctx).fixture in by_name.values()


def test_a_fixture_from_one_room_suggests_that_rooms_name():
    book = Book()
    for i in range(20):
        use, ctx = flush(i, "Hall Bath" if i < 16 else None)
        book.add(use, ctx)
    book.regroup()
    (toilet,) = book.fixtures.values()
    (s,) = book.suggestions(toilet.id)
    assert s.action == "name" and s.name == "Hall Bath Toilet" and s.share == pytest.approx(0.8)
    with pytest.raises(FixtureError):
        book.split_by_room(toilet.id)


def test_a_fixture_whose_uses_start_while_the_washer_runs_is_the_washers():
    book = Book()
    rng = random.Random(3)
    for i in range(60):  # house uses: flushes, washer rarely on
        use, _ = flush(i)
        book.add(use, {"binary_sensor.washer_running": "on" if i % 20 == 0 else "off"})
    for i in range(12):  # washer fills: 1.6 gal/min for 14 s, the washer running
        start = T0 + 5 * 10**6 + i * 1800
        flow = 1.6 * GPM * rng.uniform(0.97, 1.03)
        book.add(Use(start=start, end=start + 14, flow=flow, peak=flow, volume=flow * 14 / 60),
                 {"binary_sensor.washer_running": "on"})
    book.regroup()
    fill = next(f for f in book.fixtures.values() if f.kind != "toilet")
    (s,) = book.suggestions(fill.id, HINTS)
    assert s.action == "appliance" and s.name == "Washer" and s.entity_id == "binary_sensor.washer_running"
    toilet = next(f for f in book.fixtures.values() if f.kind == "toilet")
    assert book.suggestions(toilet.id, HINTS) == []


def test_a_busy_kitchen_active_during_flushes_isnt_credited_with_them():
    book = Book()
    rng = random.Random(4)
    for i in range(40):  # flushes: their bathroom, and half the time the kitchen too (sometimes the latest)
        bath = "Hall Bath" if i % 2 else "Primary Bath"
        busy = i % 4 < 2
        use, _ = flush(i)
        book.add(use, {"room": "Kitchen" if busy else bath, "rooms": f"{bath},Kitchen" if busy else bath})
    for i in range(40):  # kitchen faucet uses
        start = T0 + 3 * 10**6 + i * 3600
        flow = 0.6 * GPM * rng.uniform(0.95, 1.05)
        book.add(Use(start=start, end=start + 30, flow=flow, peak=flow, volume=flow / 2),
                 {"room": "Kitchen", "rooms": "Kitchen"})
    book.regroup()
    toilet = next(f for f in book.fixtures.values() if f.kind == "toilet")
    names = {f.name for f in book.split_by_room(toilet.id)}
    assert names == {"Hall Bath Toilet", "Primary Bath Toilet"}


# --- the room someone left (0.2.7) ----------------------------------------------------------------------------------


def test_a_timeline_says_when_it_stopped_after_a_moment():
    t = tl((0, "off"), (100, "on"), (200, "off"), (400, "on"), (900, "off"))
    assert t.stops_after(T0 + 150, 180) == T0 + 200  # on then, off 50 s later
    assert t.stops_after(T0 + 300, 180) is None  # it comes on at 400 and stops at 900: too late
    assert t.stops_after(T0 + 300, 700) == T0 + 900
    assert t.stops_after(T0 + 950, 180) is None  # off, and nothing after


def test_a_short_uses_room_is_the_one_someone_left_just_after_it():
    # someone in the Hall Bath since 60 s before; someone walked into the Primary Bath later and stays
    lines = {"binary_sensor.hall_motion": tl((0, "off"), (40, "on"), (160, "off")),
             "binary_sensor.primary_motion": tl((0, "off"), (90, "on"), (2000, "off"))}
    assert HINTS.room_at(T0 + 100, lines) == "Primary Bath"  # the latest start
    assert HINTS.context(T0 + 100, lines, T0 + 130)["room"] == "Hall Bath"  # left 30 s after the end
    assert HINTS.context(T0 + 100, lines)["room"] == "Primary Bath"  # no end known: the latest start


def test_a_long_use_keeps_the_latest_start():
    lines = {"binary_sensor.hall_motion": tl((0, "off"), (40, "on"), (700, "off")),
             "binary_sensor.primary_motion": tl((0, "off"), (90, "on"), (2000, "off"))}
    assert HINTS.context(T0 + 100, lines, T0 + 600)["room"] == "Primary Bath"


def test_a_door_or_a_light_going_off_isnt_someone_leaving():
    hints = Hints(rooms=[RoomHint("binary_sensor.hall_door", "Hall Bath", presence=False), RoomHint("light.hall", "Hall Bath"),
                         RoomHint("binary_sensor.primary_motion", "Primary Bath")])
    lines = {"binary_sensor.hall_door": tl((0, "off"), (40, "on"), (150, "off")),
             "light.hall": tl((0, "off"), (40, "on"), (150, "off")),
             "binary_sensor.primary_motion": tl((0, "off"), (60, "on"), (2000, "off"))}
    assert hints.room_left(T0 + 100, T0 + 130, lines) is None


# --- humidity (0.2.7) -----------------------------------------------------------------------------------------------


def test_the_rooms_whose_humidity_rose_after_a_use_started():
    hints = Hints(humidity=[HumidityHint("sensor.hall_humidity", "Hall Bath"), HumidityHint("sensor.primary_humidity", "Primary Bath")])
    lines = {"sensor.hall_humidity": tl((0, "48"), (300, "61"), (900, "70")),
             "sensor.primary_humidity": tl((0, "50"), (500, "53"))}
    assert hints.humid_rooms(T0 + 60, lines) == {"humid": "Hall Bath"}
    assert hints.humid_rooms(T0 + 5000, lines) == {}
    assert hints.later and not Hints().later


def test_hints_with_humidity_and_presence_round_trip():
    hints = Hints(rooms=[RoomHint("binary_sensor.hall_door", "Hall Bath", presence=False)],
                  humidity=[HumidityHint("sensor.hall_humidity", "Hall Bath")])
    assert Hints.from_dict(hints.to_dict()) == hints
    old = {"rooms": [{"entity_id": "binary_sensor.x", "room": "Hall Bath"}], "appliances": []}
    assert Hints.from_dict(old).rooms[0].presence and Hints.from_dict(old).humidity == []
