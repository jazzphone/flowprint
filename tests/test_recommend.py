"""Recommendations, hot water, exhaust fans and the power scan."""

from __future__ import annotations

import random

import pytest
from flowprint_engine import GPM, Book, FixtureError, Hints, RoomHint, Timeline, Use, accept_sure, apply, recommend
from flowprint_engine.hints import FAN_AFTER_S, WaterHeaterHint
from flowprint_engine.power import scan

T0 = 946684800.0  # 2000-01-01


def uses(n, gpm, secs, seed, at=0.0):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        flow = gpm * GPM * rng.uniform(0.96, 1.04)
        dur = secs * rng.uniform(0.92, 1.08)
        start = T0 + at + i * 3600
        out.append(Use(start=start, end=start + dur, flow=flow, peak=flow, volume=flow * dur / 60))
    return out


def ctx(room=None, hot=None, fan=None, **more):
    c = dict(more)
    if room is None and hot is None and fan is None:
        return c
    if room:
        c["room"] = c["rooms"] = room
    if hot is not None:
        c["hot"], c["hot_rate"] = ("hot" if hot >= 0.147 else "cold" if hot < 0.044 else "warm"), f"{hot:.4f}"
    if fan:
        c["fans"] = fan
    return c


def house(**kw):
    """Flushes from two bathrooms (cold), a shower (hot, its fan on), kitchen faucet uses (warm)."""
    book = Book()
    for i, u in enumerate(uses(60, 3.0, 32, 1)):
        book.add(u, ctx("Hall Bath" if i % 3 else "Primary Bath", hot=0.01))
    for u in uses(20, 2.2, 480, 2, at=10**6):
        book.add(u, ctx("Primary Bath", hot=0.2, fan="Primary Bath"))
    for u in uses(60, 0.6, 30, 3, at=2 * 10**6):
        book.add(u, ctx("Kitchen", hot=0.08))
    book.regroup()
    return book


def by_kind(book, kind):
    return next(f for f in book.fixtures.values() if f.kind == kind)


# --- recommendations -------------------------------------------------------------------------------------------------


def test_identical_toilets_in_two_rooms_are_a_sure_split_named_for_each_room():
    book = house()
    rec = recommend(book, by_kind(book, "toilet").id)
    assert rec.action == "split_by_room" and rec.confidence == "high"
    assert rec.names == ["Hall Bath Toilet", "Primary Bath Toilet"]
    assert "cold water only" in rec.reasons
    assert rec.text == "Split it into Hall Bath Toilet and Primary Bath Toilet"


def test_a_hot_shower_with_its_fan_is_a_sure_keep_named_for_its_room():
    book = house()
    rec = recommend(book, by_kind(book, "shower").id)
    assert (rec.action, rec.names, rec.confidence) == ("keep", ["Primary Bath Shower"], "high")
    assert any("fan ran" in r for r in rec.reasons) and "it draws hot water" in rec.reasons


def test_a_toilet_shaped_fixture_that_draws_hot_water_is_doubted():
    book = Book()
    for u in uses(20, 3.0, 32, 1):
        book.add(u, ctx("Hall Bath", hot=0.3))
    book.regroup()
    (fx,) = book.fixtures.values()
    rec = recommend(book, fx.id)
    assert rec.confidence != "high" and any("which a toilet doesn't" in r for r in rec.reasons)


def test_a_fixture_like_one_already_kept_is_recommended_to_join_it():
    book = house()
    faucet = by_kind(book, "faucet")
    apply(book, recommend(book, faucet.id))
    assert book.fixtures[faucet.id].name == "Kitchen Faucet"
    for u in uses(25, 0.6, 140, 4, at=3 * 10**6):  # longer kitchen uses: another crowd, the same faucet
        book.add(u, ctx("Kitchen", hot=0.08))
    book.regroup()
    other = next(f for f in book.fixtures.values() if not f.confirmed and f.kind == "faucet")
    rec = recommend(book, other.id)
    assert rec.action == "merge" and rec.names == ["Kitchen Faucet"] and rec.text == "Add it to Kitchen Faucet"
    apply(book, rec)
    assert other.id not in book.fixtures and len(book.uses_of(faucet.id)) == 85


def test_a_split_joins_a_room_already_kept():
    book = house()
    toilet = by_kind(book, "toilet")
    hall = book.split_by_room(toilet.id)[0]
    assert hall.name == "Hall Bath Toilet"
    book.merge(hall.id, next(f.id for f in book.fixtures.values() if f.name == "Primary Bath Toilet"))
    book.rename(hall.id, "Hall Bath Toilet")
    for i, u in enumerate(uses(30, 3.0, 32, 5, at=4 * 10**6)):
        book.add(u, ctx("Hall Bath" if i % 2 else "Guest Bath", hot=0.01))
    book.regroup()
    fresh = next((f for f in book.fixtures.values() if not f.confirmed and f.kind == "toilet"), None)
    if fresh is not None:  # the new flushes crowd apart from the kept ones
        rec = recommend(book, fresh.id)
        assert rec.action == "split_by_room" and hall.id in rec.joins
        apply(book, rec)
        assert {f.name for f in book.fixtures.values() if f.confirmed and f.kind == "toilet"} >= {
            "Hall Bath Toilet", "Guest Bath Toilet"}


def test_an_appliance_followed_fixture_is_named_for_the_appliance():
    book = house()
    for u in uses(30, 1.6, 14, 6, at=5 * 10**6):
        book.add(u, ctx(**{"sensor.laundry_power": "on"}))
    for r in book.records:
        r.context.setdefault("sensor.laundry_power", "off")
    book.regroup()
    fill = next(f for f in book.fixtures.values() if not f.confirmed and abs(f.parts[0].center[1]) < 12)
    hints = Hints(appliances=[__import__("flowprint_engine").ApplianceHint("sensor.laundry_power", "Laundry", 20)])
    rec = recommend(book, fill.id, hints)
    assert (rec.action, rec.names, rec.kind) == ("appliance", ["Laundry"], "appliance")


def test_a_fixture_with_no_room_is_kept_by_its_kind_with_low_confidence():
    book = Book()
    for u in uses(10, 2.4, 150, 7):
        book.add(u, {})
    book.regroup()
    (fx,) = book.fixtures.values()
    rec = recommend(book, fx.id)
    assert rec.confidence == "low" and rec.action == "keep"


def test_accepting_the_sure_ones_keeps_the_house_named():
    book = house()
    done = accept_sure(book, None, list(book.fixtures))
    assert len(done) >= 2
    assert {f.name for f in book.fixtures.values() if f.confirmed} >= {
        "Hall Bath Toilet", "Primary Bath Toilet", "Primary Bath Shower"}


def test_applying_a_merge_whose_target_is_gone_says_so():
    book = house()
    rec = recommend(book, by_kind(book, "faucet").id)
    rec.action, rec.joins = "merge", ["f999"]
    with pytest.raises(FixtureError):
        apply(book, rec)


# --- hot water and fans ----------------------------------------------------------------------------------------------


def tl(*changes):
    t = Timeline()
    for at, state in changes:
        t.add(T0 + at, state)
    return t


def test_the_tanks_drop_per_liter_says_hot_warm_or_cold():
    hints = Hints(water_heater=WaterHeaterHint("sensor.tank", fahrenheit=True))
    lines = {"sensor.tank": tl((0, "120"), (200, "110"), (600, "100"), (1200, "104"))}
    hot = hints.hot_water(T0 + 10, T0 + 500, 70.0, lines)  # 20 °F (11 °C) over 70 L
    assert hot["hot"] == "hot" and float(hot["hot_rate"]) == pytest.approx(11.11 / 70, rel=0.01)
    lines = {"sensor.tank": tl((0, "120"), (300, "119.8"))}
    assert hints.hot_water(T0 + 10, T0 + 40, 6.0, lines)["hot"] == "cold"
    assert Hints().hot_water(T0, T0 + 10, 5.0, lines) == {}


def test_an_exhaust_fan_turned_on_minutes_into_a_shower_counts_and_is_named():
    hints = Hints(rooms=[RoomHint("fan.primary", "Primary Bath", FAN_AFTER_S, True),
                         RoomHint("binary_sensor.hall", "Hall Bath")])
    lines = {"fan.primary": tl((0, "off"), (400, "on")), "binary_sensor.hall": tl((0, "off"))}
    c = hints.context(T0 + 100, lines)
    assert c["rooms"] == "Primary Bath" and c["fans"] == "Primary Bath"
    assert Hints.from_dict(hints.to_dict()) == hints


# --- the power scan --------------------------------------------------------------------------------------------------


def test_the_power_scan_finds_the_circuit_that_runs_with_a_fixtures_uses():
    book = house()
    fills = uses(30, 1.6, 14, 8, at=6 * 10**6)
    for u in fills:
        book.add(u, {})
    book.regroup()
    end = max(r.end for r in book.records)
    washer, fridge = [], []
    rng = random.Random(9)
    t = T0 - 3600
    while t < end + 3600:
        near = any(u.start - 600 <= t <= u.end + 300 for u in fills)
        washer.append((t, 400.0 if near else 3.0))
        fridge.append((t, 150.0 if rng.random() < 0.25 else 5.0))  # a compressor's cycles, at no water's pace
        t += 300
    (m,) = scan(book, {"sensor.washer_power": washer, "sensor.fridge_power": fridge})
    assert m.entity_id == "sensor.washer_power" and m.share > 0.9 and 30 <= m.on_above <= 40
    assert book.fixtures[m.fixture_id].kind == "faucet"


def test_the_power_scan_skips_a_circuit_that_runs_with_showers_or_toilets():
    book = house()
    end = max(r.end for r in book.records)
    showers = [r for r in book.records if r.duration > 300]
    heater, t = [], T0 - 3600
    while t < end + 3600:  # a water heater: on with every shower
        heater.append((t, 4000.0 if any(r.start - 300 <= t <= r.end + 300 for r in showers) else 2.0))
        t += 300
    assert scan(book, {"sensor.water_heater_power": heater}) == []


def test_the_sure_list_reads_as_it_will_be_done_and_leaves_the_book_alone():
    from flowprint_engine import plan_sure

    book = house()
    for u in uses(25, 0.6, 140, 4, at=3 * 10**6):  # the kitchen faucet used another way: a second candidate
        book.add(u, ctx("Kitchen", hot=0.08))
    book.regroup()
    before = book.to_dict()
    plan = plan_sure(book, None, list(book.fixtures))
    kitchen = [rec.text for _, rec in plan if "Kitchen Faucet" in rec.text]
    assert kitchen == ["Keep it as Kitchen Faucet", "Add it to Kitchen Faucet"]
    assert book.to_dict() == before
    assert [rec.text for rec in accept_sure(book, None, list(book.fixtures))] == [rec.text for _, rec in plan]


# --- kept fixtures, checked again --------------------------------------------------------------------------------------


def test_a_kept_fixture_with_no_uses_left_is_to_be_removed_and_removing_unsorts_its_uses():
    from flowprint_engine import recheck

    book = house()
    faucet = by_kind(book, "faucet")
    book.rename(faucet.id, "Laundry Room Faucet")
    for r in book.uses_of(faucet.id):
        r.fixture = None
    rec = recheck(book, faucet.id)
    assert (rec.action, rec.text, rec.confidence) == ("remove", "Remove it", "high")
    shower = by_kind(book, "shower")
    book.rename(shower.id, "Primary Bath Shower")
    book.remove(shower.id)
    assert shower.id not in book.fixtures and len(book.unsorted()) == 80


def test_a_kept_fixture_an_appliance_follows_is_renamed_or_added_to_it():
    from flowprint_engine import ApplianceHint, recheck

    book = house()
    for u in uses(30, 1.6, 14, 6, at=5 * 10**6):
        book.add(u, {"sensor.laundry_power": "on"})
    for r in book.records:
        r.context.setdefault("sensor.laundry_power", "off")
    book.regroup()
    fill = next(f for f in book.fixtures.values() if not f.confirmed and f.kind == "faucet"
                and all(r.context["sensor.laundry_power"] == "on" for r in book.uses_of(f.id)))
    book.rename(fill.id, "Faucet")  # kept by mistake under its shape's name
    hints = Hints(appliances=[ApplianceHint("sensor.laundry_power", "Laundry", 20)])
    rec = recheck(book, fill.id, hints)
    assert (rec.action, rec.names, rec.kind) == ("rename", ["Laundry"], "appliance")
    apply(book, rec)
    assert book.fixtures[fill.id].name == "Laundry" and book.fixtures[fill.id].kind == "appliance"


def test_a_kept_fixture_still_named_for_its_shape_is_renamed_for_its_room_or_joins_it():
    from flowprint_engine import recheck

    book = house()
    shower = by_kind(book, "shower")
    book.rename(shower.id, "Shower 2")
    assert recheck(book, shower.id).text == "Rename it Primary Bath Shower"
    faucet = by_kind(book, "faucet")
    book.rename(faucet.id, "Kitchen Faucet")
    for u in uses(25, 0.6, 140, 4, at=3 * 10**6):
        book.add(u, ctx("Kitchen", hot=0.08))
    book.regroup()
    other = next(f for f in book.fixtures.values() if not f.confirmed and f.kind == "faucet")
    book.rename(other.id, "Faucet 3")
    assert recheck(book, other.id).text == "Add it to Kitchen Faucet"


def test_a_room_named_fixture_moves_another_rooms_uses_but_is_never_merged_into_it():
    from flowprint_engine import recheck

    book = house()
    quick = by_kind(book, "faucet")
    book.rename(quick.id, "Kitchen Faucet")
    for i, u in enumerate(uses(40, 0.6, 110, 9, at=7 * 10**6)):  # a bathroom faucet's crowd, half of it kitchen uses
        book.add(u, ctx("Primary Bath" if i % 2 else "Kitchen", hot=0.08))
    book.regroup()
    slow = next(f for f in book.fixtures.values() if not f.confirmed and f.kind == "faucet")
    book.rename(slow.id, "Primary Bath Faucet")
    rec = recheck(book, slow.id)
    assert rec.action == "move" and rec.text == "Move its Kitchen uses to Kitchen Faucet"
    before = len(book.uses_of(quick.id))
    apply(book, rec)
    assert slow.id in book.fixtures and len(book.uses_of(quick.id)) == before + 20
    assert all(r.context["room"] == "Primary Bath" for r in book.uses_of(slow.id))
    # 0.2.19: they stay moved, nothing is offered again, and the faucet took no copies of the other's shape
    parts = len(quick.parts)
    for _ in range(3):
        book.regroup()
        assert recheck(book, slow.id) is None and recheck(book, quick.id) is None
    assert len(book.uses_of(quick.id)) == before + 20 and len(quick.parts) <= parts


def test_a_fixtures_copied_and_unused_parts_go_when_it_regroups():
    from flowprint_engine.fixtures import Part

    book = house()
    faucet = by_kind(book, "faucet")
    book.rename(faucet.id, "Kitchen Faucet")
    (own,) = faucet.parts
    faucet.parts += [Part(own.center, own.spread), Part((own.center[0] + 0.2, own.center[1]), own.spread),
                     Part((own.center[0] + 30, own.center[1]), own.spread)]  # two copies, and a shape no use has
    n = len(book.uses_of(faucet.id))
    book.regroup()
    assert len(faucet.parts) == 1 and len(book.uses_of(faucet.id)) == n


# --- hands washed after a flush --------------------------------------------------------------------------------------


def flushes_then_washes(book, room_seen, n=8, at=8 * 10**6):
    """n flushes in the Hall Bath's kept toilet, each followed a minute later by a sink use the kitchen's motion saw."""
    out = []
    for i, (flush, wash) in enumerate(zip(uses(n, 3.0, 32, 20, at=at), uses(n, 0.6, 30, 21, at=at + 90),
                                          strict=True)):
        book.add(flush, ctx("Hall Bath", hot=0.01))
        out.append(book.add(wash, ctx(room_seen, hot=0.08)))
    return out


def test_a_sink_use_right_after_a_flush_is_credited_to_that_bathroom():
    book = house()
    toilet = by_kind(book, "toilet")
    hall = book.split_by_room(toilet.id)[0]
    assert hall.name == "Hall Bath Toilet"
    washes = flushes_then_washes(book, "Kitchen")
    book.regroup()
    assert all(r.context.get("after") == "Hall Bath" for r in washes)
    fx = book.fixtures[washes[0].fixture]
    assert book.credited_rooms([washes[0]]) == {washes[0].id: "Hall Bath"}
    assert fx.kind == "faucet"


def test_a_bathroom_with_a_toilet_but_no_faucet_kept_gets_a_new_one_from_the_hand_washing():
    from flowprint_engine import recheck

    book = house()
    hall = book.split_by_room(by_kind(book, "toilet").id)[0]
    faucet = by_kind(book, "faucet")
    book.rename(faucet.id, "Kitchen Faucet")
    flushes_then_washes(book, "Kitchen")
    book.regroup()
    rec = recheck(book, faucet.id)
    assert rec is not None and rec.text == "Move its Hall Bath uses to a new Hall Bath Faucet"
    (new,) = apply(book, rec)
    assert new.name == "Hall Bath Faucet" and new.confirmed and new.kind == "faucet"
    assert len(book.uses_of(new.id)) == 8 and hall.id in book.fixtures


def test_a_flush_just_before_means_someone_was_there():
    book = house()
    book.split_by_room(by_kind(book, "toilet").id)
    washes = flushes_then_washes(book, None)
    w = __import__("flowprint_engine").LeakWatch(book)
    assert all(not w.use(r) for r in washes)  # (hand-washing after flushes: no refills)


def test_a_toilets_shape_in_the_kitchen_is_not_a_kitchen_toilet():
    book = house()
    faucet = by_kind(book, "faucet")
    book.rename(faucet.id, "Kitchen Faucet")
    for u in uses(20, 2.1, 30, 30, at=9 * 10**6):  # the kitchen faucet run full: a toilet's flow and length
        book.add(u, ctx("Kitchen", hot=0.01))
    book.regroup()
    odd = next(f for f in book.fixtures.values() if not f.confirmed and f.kind == "toilet"
               and all(r.context.get("room") == "Kitchen" for r in book.uses_of(f.id)))
    rec = recommend(book, odd.id)
    assert rec.kind == "faucet" and rec.text == "Add it to Kitchen Faucet" and rec.confidence != "high"
    assert any("which has no toilet" in r for r in rec.reasons)


def test_a_bathroom_is_one_named_so_or_one_with_a_toilet_kept():
    from flowprint_engine.recommend import is_bathroom

    book = house()
    assert is_bathroom(book, "Hall Bath") and is_bathroom(book, "Powder Room") and not is_bathroom(book, "Kitchen")
    toilet = by_kind(book, "toilet")
    book.rename(toilet.id, "Jack and Jill Toilet")
    assert is_bathroom(book, "Jack and Jill")


# --- 0.2.7: appliance fills, humidity, what else a use could have been ------------------------------------------------


def test_a_washers_fill_right_after_a_flush_is_no_hand_wash():
    book = house()
    book.split_by_room(by_kind(book, "toilet").id)
    fills = uses(30, 1.2, 25, 30, at=9 * 10**6)
    for u in fills:
        book.add(u, ctx("Laundry Room"))
    book.regroup()
    washer = book.fixtures[book.records[-1].fixture]
    book.rename(washer.id, "Laundry")
    book.set_kind(washer.id, "appliance")
    # each fill a minute after a Hall Bath flush
    for flush, fill in zip(uses(6, 3.0, 32, 31, at=10 * 10**6), uses(6, 1.2, 25, 32, at=10 * 10**6 + 60), strict=True):
        book.add(flush, ctx("Hall Bath", hot=0.01))
        rec = book.add(fill, ctx("Laundry Room"))
        assert rec.fixture == washer.id and "after" not in rec.context


def test_a_long_use_whose_humidity_rose_in_one_bathroom_is_credited_there():
    book = house()
    showers = book.uses_of(by_kind(book, "shower").id)
    for r in showers[:5]:
        r.context.update({"room": "Kitchen", "rooms": "Kitchen", "humid": "Hall Bath"})
    credited = book.credited_rooms(showers)
    assert all(credited[r.id] == "Hall Bath" for r in showers[:5])
    assert credited[showers[6].id] == "Primary Bath"


def test_what_else_a_use_could_have_been_is_the_other_kept_fixtures_it_fits():
    book = Book()
    for u in uses(40, 0.6, 30, 40):
        book.add(u, ctx("Kitchen"))
    for u in uses(40, 0.62, 31, 41, at=10**6):
        book.add(u, ctx("Hall Bath"))
    book.regroup()
    faucet = by_kind(book, "faucet")
    book.split_by_room(faucet.id)
    kept = sorted(f.name for f in book.fixtures.values() if f.confirmed)
    assert kept == ["Hall Bath Faucet", "Kitchen Faucet"]
    rec = book.add(uses(1, 0.61, 30, 42, at=3 * 10**6)[0], ctx("Kitchen"))
    other = book.alternatives(rec)
    assert len(other) == 1 and other[0] != rec.fixture and book.fixtures[other[0]].confirmed


# --- 0.2.7: running now, and teaching ---------------------------------------------------------------------------------


def kept_house():
    """A kept Hall Bath Toilet and Kitchen Faucet."""
    book = Book()
    for u in uses(30, 3.0, 32, 50):
        book.add(u, ctx("Hall Bath"))
    for u in uses(30, 0.6, 30, 51, at=10**6):
        book.add(u, ctx("Kitchen"))
    book.regroup()
    book.rename(by_kind(book, "toilet").id, "Hall Bath Toilet")
    book.rename(by_kind(book, "faucet").id, "Kitchen Faucet")
    return book


def test_a_running_use_is_guessed_by_its_flow_and_how_long_it_has_run():
    book = kept_house()
    toilet, faucet = by_kind(book, "toilet").id, by_kind(book, "faucet").id
    assert book.guess_live(3.0 * GPM, 10)[0] == toilet
    assert book.guess_live(0.6 * GPM, 10) == [faucet]
    assert book.guess_live(3.0 * GPM, 600) == []  # no flush runs ten minutes
    assert book.guess_live(9.0 * GPM, 10) == []  # nothing kept runs like that


def test_teaching_makes_a_new_kept_fixture_from_what_ran():
    book = kept_house()
    rec = book.add(uses(1, 1.1, 20, 52, at=5 * 10**6)[0], ctx("Hall Bath"))
    fx = book.taught(rec.id, name="Hall Bath Sink", kind="faucet")
    assert fx.confirmed and fx.name == "Hall Bath Sink" and fx.kind == "faucet"
    assert rec.fixture == fx.id and rec.pinned
    book.regroup()
    assert rec.fixture == fx.id and fx.id in book.fixtures
    nxt = book.add(uses(1, 1.1, 21, 53, at=6 * 10**6)[0], ctx("Hall Bath"))
    assert nxt.fixture == fx.id


def test_teaching_a_kept_fixture_a_shape_it_hadnt_shown_gives_it_a_part():
    book = kept_house()
    faucet = by_kind(book, "faucet")
    rec = book.add(uses(1, 1.6, 90, 54, at=5 * 10**6)[0], ctx("Kitchen"))  # the faucet run full, filling a pot
    assert rec.fixture != faucet.id
    book.taught(rec.id, faucet.id)
    assert rec.fixture == faucet.id and len(faucet.parts) == 2


# --- 0.2.8: what's in each room ---------------------------------------------------------------------------------------


def test_a_room_said_to_have_only_a_sink_is_never_a_toilets():
    book = Book()
    for i, u in enumerate(uses(60, 3.0, 32, 60)):  # one toilet, its flushes seen half in a sink-only room next door
        book.add(u, ctx("Hall Bath" if i % 2 else "Hall Half Bath", hot=0.01))
    book.regroup()
    toilet = by_kind(book, "toilet")
    assert recommend(book, toilet.id).action == "split_by_room"  # unsaid, a "Half Bath" could hold a toilet by its name
    book.inventory = {"Hall Bath": {"toilet": 1, "faucet": 1}, "Hall Half Bath": {"faucet": 1}}  # said: a sink only
    rec = recommend(book, toilet.id)
    assert rec.action == "keep" and rec.names == ["Hall Bath Toilet"], rec
    book.rename(toilet.id, "Hall Bath Toilet")
    assert set(book.credited_rooms(book.uses_of(toilet.id)).values()) == {"Hall Bath"}


def test_what_a_room_can_have_by_what_was_said_else_by_its_name():
    book = Book()
    book.inventory = {"Laundry Room": {"appliance": 1}, "Kid's Bathroom": {"faucet": 1}}
    assert not book.may_have("Laundry Room", "faucet") and book.may_have("Laundry Room", "appliance")
    assert not book.may_have("Kid's Bathroom", "toilet") and not book.may_have("Kid's Bathroom", "shower")
    assert book.may_have("Hall Bath", "toilet") and not book.may_have("Kitchen", "toilet")  # not said: its name
    assert book.may_have("Kitchen", "faucet") and book.may_have("Anywhere", "small")


def test_what_a_room_has_that_no_kept_fixture_is_yet():
    book = kept_house()  # a kept Hall Bath Toilet and Kitchen Faucet
    book.inventory = {"Hall Bath": {"toilet": 1, "faucet": 1, "shower": 1}, "Kitchen": {"faucet": 1, "appliance": 1}}
    assert book.not_found() == [{"room": "Hall Bath", "kind": "shower", "count": 1}, {"room": "Hall Bath", "kind": "faucet", "count": 1}]


def test_a_taught_fixture_learns_its_flow_not_how_long_it_was_run():
    book = kept_house()
    rec = book.add(uses(1, 0.45, 15, 70, at=5 * 10**6)[0], ctx("Hall Bath"))  # a 15 s countdown at the sink
    fx = book.taught(rec.id, name="Hall Bath Sink", kind="faucet")
    for secs, seed in ((6, 71), (60, 72), (120, 73)):  # quick, long, longer: the same sink
        nxt = book.add(uses(1, 0.45, secs, seed, at=6 * 10**6 + secs)[0], ctx("Hall Bath"))
        assert nxt.fixture == fx.id, secs


# --- 0.2.16: teaching something new beside what Flowprint already found -----------------------------------------------


def test_teaching_a_new_fixture_names_the_group_of_uses_like_it_nobody_named():
    book = kept_house()
    for u in uses(12, 0.4, 15, 90, at=3 * 10**6):  # a fridge's dispenser: Flowprint grouped it, nobody named it
        book.add(u, ctx("Kitchen"))
    book.regroup()
    (group,) = [f for f in book.fixtures.values() if not f.confirmed]
    rec = book.add(uses(1, 0.4, 14, 91, at=4 * 10**6)[0], ctx("Kitchen"))
    assert book.room_named("Kitchen Fridge Dispenser") == "Kitchen"
    assert book.lookalikes(rec.id, kept=False, room="Kitchen") == [group.id]
    assert book.lookalikes(rec.id, kept=False, room="Hall Bath") == []  # (its uses are the kitchen's)
    fx = book.taught(rec.id, name="Kitchen Fridge Dispenser", kind="small", adopt=group.id)
    assert fx.id == group.id and fx.confirmed and fx.name == "Kitchen Fridge Dispenser" and fx.kind == "small"
    assert len(book.uses_of(fx.id)) == 13  # its uses came with it: one fixture, not two
    book.regroup()
    assert len(book.uses_of(fx.id)) == 13


def test_a_new_fixture_that_runs_like_a_kept_one_of_its_room_has_a_lookalike():
    book = kept_house()
    faucet = by_kind(book, "faucet")
    rec = book.add(uses(1, 0.6, 30, 92, at=4 * 10**6)[0], ctx("Kitchen"))
    fx = book.taught(rec.id, name="Kitchen Pot Filler", kind="faucet")
    assert book.lookalikes(rec.id, kept=True, room="Kitchen", but=fx.id) == [faucet.id]
    assert book.lookalikes(rec.id, kept=True, room="Hall Bath", but=fx.id) == []
    book.merge(faucet.id, fx.id)  # the person says they're one
    assert fx.id not in book.fixtures and rec.fixture == faucet.id


def test_a_rooms_other_fixtures_are_not_found_until_one_is_kept_by_its_name():
    book = kept_house()
    book.inventory = {"Kitchen": {"faucet": 1, "others": ["Fridge Dispenser", "Pot Filler"]}}
    assert book.not_found() == [
        {"room": "Kitchen", "kind": "small", "count": 1, "name": "Kitchen Fridge Dispenser"},
        {"room": "Kitchen", "kind": "faucet", "count": 1, "name": "Kitchen Pot Filler"}]
    rec = book.add(uses(1, 0.4, 14, 93, at=4 * 10**6)[0], ctx("Kitchen"))
    book.taught(rec.id, name="Kitchen Fridge Dispenser", kind="small")
    assert [i["name"] for i in book.not_found()] == ["Kitchen Pot Filler"]


def test_other_fixtures_as_a_person_types_them():
    from flowprint_engine.fixtures import other_kind, other_names

    assert other_names("fridge dispenser,  Ice maker, , Fridge Dispenser") == ["Fridge Dispenser", "Ice Maker"]
    assert other_names(None) == [] and other_names(["Bar Sink"]) == ["Bar Sink"]
    assert [other_kind(n) for n in ("Fridge Dispenser", "Ice Maker", "Pot Filler", "Bar Sink", "Garden Hose")] == [
        "small", "small", "faucet", "faucet", "irrigation"]


# --- 0.2.14: the sink after a shower, and the tank after a big draw ----------------------------------------------------


def shower_house():
    book = kept_house()
    for u in uses(20, 2.2, 480, 80, at=10**7):
        book.add(u, ctx("Hall Bath", hot=0.2))
    book.regroup()
    shower = next(f for f in book.fixtures.values() if f.kind == "shower")
    book.rename(shower.id, "Hall Bath Shower")
    return book, shower


def test_a_short_use_just_after_a_shower_is_credited_to_that_bathroom_if_it_shows_someone():
    book, shower = shower_house()
    end = book.uses_of(shower.id)[-1].end
    at = lambda m: end + m * 60 - T0
    both = book.add(uses(1, 0.6, 40, 81, at=at(4))[0], {"room": "Kitchen", "rooms": "Hall Bath,Kitchen"})
    assert both.context.get("after") == "Hall Bath"  # the bathroom active too: its sink
    quiet = book.add(uses(1, 0.6, 40, 82, at=at(5))[0], {})
    assert quiet.context.get("after") == "Hall Bath"  # nothing else said: its sink
    kitchen = book.add(uses(1, 0.6, 40, 83, at=at(6))[0], ctx("Kitchen"))
    assert "after" not in kitchen.context  # only the kitchen active: left to the hints
    late = book.add(uses(1, 0.6, 40, 84, at=at(12))[0], {})
    assert "after" not in late.context  # too long after
    long = book.add(uses(1, 0.6, 400, 85, at=at(3))[0], {})
    assert "after" not in long.context  # not a sink's length


def test_the_tank_is_busy_just_after_a_big_draw():
    from flowprint_engine.hints import ApplianceHint, Timeline, WaterHeaterHint

    book, shower = shower_house()
    last = book.uses_of(shower.id)[-1]
    assert book.tank_busy(last.end + 300) and not book.tank_busy(last.end + 1200)
    small = book.add(uses(1, 3.0, 30, 86, at=2 * 10**7)[0], ctx("Hall Bath"))  # a flush: a small draw
    assert not book.tank_busy(small.end + 60)
    hints = Hints(water_heater=WaterHeaterHint("sensor.tank"), appliances=[ApplianceHint("x", "x")])
    line = Timeline()
    line.add(T0, "120")
    line.add(T0 + 30, "110")
    assert hints.later_context(T0, T0 + 20, 5.0, {"sensor.tank": line})["hot"] == "hot"
    assert "hot" not in hints.later_context(T0, T0 + 20, 5.0, {"sensor.tank": line}, tank_busy=True)


def test_an_appliance_no_longer_set_up_is_no_recommendation():
    from flowprint_engine import ApplianceHint, recheck

    book = Book()
    for u in uses(30, 0.2, 4, 90):  # every use while a dehumidifier ran: once an appliance hint, since removed
        book.add(u, ctx("Kitchen", **{"sensor.dehumidifier_power": "on"}))
    for u in uses(60, 3.0, 32, 91, at=10**6):
        book.add(u, ctx("Hall Bath", **{"sensor.dehumidifier_power": "off"}))
    book.regroup()
    small = next(f for f in book.fixtures.values() if f.kind in ("small", "faucet"))
    book.rename(small.id, "Faucet 2")
    old = Hints(appliances=[ApplianceHint("sensor.dehumidifier_power", "Dehumidifier")])
    assert recheck(book, small.id, old).names == ["Dehumidifier"]  # while it's set up
    rec = recheck(book, small.id, Hints())  # removed: never named for it (its room may name it instead)
    assert rec is None or (rec.entity_id is None and "Dehumidifier" not in rec.names and "sensor.dehumidifier_power" not in rec.names)


# --- 0.2.17: an appliance that counts its own water --------------------------------------------------------------------


def test_a_washers_own_meter_claims_its_fills_whatever_their_shape():
    from flowprint_engine.hints import Timeline, meter_claims

    book = Book()
    for u in uses(30, 0.6, 30, 60):
        book.add(u, ctx("Kitchen"))
    for u in uses(12, 2.3, 56, 61, at=10**6):
        book.add(u, {})
    for u in uses(12, 3.0, 32, 62, at=2 * 10**6):
        book.add(u, ctx("Hall Bath"))
    book.regroup()
    from flowprint_engine.fixtures import flow_and_duration

    def at(gpm):
        return min(book.fixtures.values(), key=lambda f: abs(flow_and_duration(f.parts[0].center)[0] / GPM - gpm))
    faucet, laundry, toilet = at(0.6), at(2.3), at(3.0)
    book.rename(faucet.id, "Kitchen Faucet")
    book.rename(laundry.id, "Laundry")
    book.set_kind(laundry.id, "appliance")
    book.rename(toilet.id, "Hall Bath Toilet")
    key = "sensor.washer_water_consumption"
    book.meters = {key}
    for u in uses(4, 2.3, 56, 63, at=3 * 10**6):  # fills the washer counted, while it ran
        book.add(u, {})
    t0 = T0 + 3 * 10**6
    rinse = book.add(Use(start=t0 + 1800, end=t0 + 1920, flow=2.46 * GPM, peak=2.46 * GPM, volume=4.9 * GPM), {})
    flush = book.add(uses(1, 3.0, 32, 64, at=3 * 10**6 + 1850)[0], ctx("Hall Bath"))
    sink = book.add(uses(1, 0.6, 30, 65, at=3 * 10**6 + 1900)[0], ctx("Kitchen"))
    assert rinse.fixture != laundry.id  # (its shape alone: not the washer's)
    line = Timeline()
    for t, gal in ((t0 - 600, 10.0), (t0 + 1500, 10.0), (t0 + 2400, 14.7)):  # read 8 minutes after the rinse fill
        line.add(t, str(gal))
    ids = meter_claims(book.records, line, GPM, book.not_claimable)
    assert rinse.id in ids and flush.id not in ids and sink.id not in ids  # (4.7 gal: the rinse; no room for the sink)
    for u in book.records[-7:-3]:
        book.claimed(key, {u.id})  # (earlier readings: its usual fills)
    book.claimed(key, ids)
    assert book.meter_fixture(key) == laundry.id and rinse.fixture == laundry.id and rinse.context[key] == "on"
    book.regroup()
    assert rinse.fixture == laundry.id and flush.fixture == toilet.id and sink.fixture == faucet.id
    # 0.2.23: a use the washer's meter didn't count isn't the washer's, though shaped like its fills
    idle = book.add(uses(1, 2.3, 56, 66, at=4 * 10**6)[0], {})
    assert idle.fixture != laundry.id
    book.regroup()
    assert idle.fixture != laundry.id and all(
        r.context.get(key) == "on" for r in book.uses_of(laundry.id) if r is not None)


# --- 0.2.18: spots ------------------------------------------------------------------------------------------------------


def test_a_spot_is_someone_there_by_a_camera_or_a_radars_distance_and_empty_only_by_a_distance():
    from flowprint_engine.hints import SPOTS, SPOTS_EMPTY, SpotHint, Timeline

    hints = Hints(spots=[SpotHint("binary_sensor.sink_camera", "Kitchen Sink"),
                         SpotHint("sensor.radar_distance", "Kitchen Sink", within=30.0)])
    cam, radar = Timeline(), Timeline()
    cam.add(T0, "off")
    radar.add(T0, "150")
    lines = {"binary_sensor.sink_camera": cam, "sensor.radar_distance": radar}
    assert hints.spot_context(T0 + 100, T0 + 130, lines) == {SPOTS_EMPTY: "Kitchen Sink"}  # (the radar: no one near)
    radar.add(T0 + 200, "0")  # (0: no target)
    assert hints.spot_context(T0 + 300, T0 + 330, lines) == {SPOTS_EMPTY: "Kitchen Sink"}
    radar.add(T0 + 410, "22")  # someone at the sink, a little into the use
    assert hints.spot_context(T0 + 400, T0 + 430, lines) == {SPOTS: "Kitchen Sink"}
    radar.add(T0 + 500, "unavailable")
    assert hints.spot_context(T0 + 560, T0 + 580, lines) == {}  # (a radar not reporting says nothing)
    cam.add(T0 + 600, "on")
    assert hints.spot_context(T0 + 610, T0 + 640, lines) == {SPOTS: "Kitchen Sink"}
    assert hints.spot_context(T0 + 610, T0 + 640, {"binary_sensor.sink_camera": cam}) == {SPOTS: "Kitchen Sink"}


def test_water_no_one_was_at_the_sink_for_goes_to_the_dispenser_beside_it():
    from flowprint_engine.hints import SPOTS, SPOTS_EMPTY

    book = Book()
    for u in uses(60, 0.5, 30, 70):
        book.add(u, ctx("Kitchen"))
    book.regroup()
    faucet = by_kind(book, "faucet")
    book.rename(faucet.id, "Kitchen Faucet")
    rec = book.add(uses(1, 0.5, 20, 71, at=10**6)[0], ctx("Kitchen"))
    disp = book.taught(rec.id, name="Kitchen Fridge Dispenser", kind="small")
    book.spot_fixtures = {"Kitchen Sink": faucet.id}
    a = book.add(uses(1, 0.5, 30, 72, at=2 * 10**6)[0], {**ctx("Kitchen"), SPOTS_EMPTY: "Kitchen Sink"})
    b = book.add(uses(1, 0.5, 30, 73, at=2 * 10**6 + 600)[0], {**ctx("Kitchen"), SPOTS: "Kitchen Sink"})
    c = book.add(uses(1, 0.5, 30, 74, at=2 * 10**6 + 1200)[0], ctx("Kitchen"))
    assert (a.fixture, b.fixture, c.fixture) == (disp.id, faucet.id, faucet.id)  # (no word from the spot: the faucet)
    assert book.guess_live(0.5 * GPM, 10, {**ctx("Kitchen"), SPOTS_EMPTY: "Kitchen Sink"})[0] == disp.id
    wide = book.add(uses(1, 1.5, 90, 75, at=2 * 10**6 + 1800)[0], {**ctx("Kitchen"), SPOTS_EMPTY: "Kitchen Sink"})
    book.regroup()
    assert a.fixture == disp.id and wide.fixture != disp.id  # (a pot filled at full flow: no dispenser's)


# --- 0.2.20: rooms settle look-alikes, habits, and what to verify --------------------------------------------------------


def test_the_uses_room_settles_two_look_alike_faucets_as_it_comes_in():
    book = Book()
    for i, u in enumerate(uses(60, 0.6, 30, 80)):
        book.add(u, ctx("Kitchen" if i % 2 else "Hall Bath"))
    book.regroup()
    faucet = by_kind(book, "faucet")
    hall = book.split_by_room(faucet.id)
    bath, kitchen = sorted(hall, key=lambda f: f.name)
    assert (kitchen.name, bath.name) == ("Kitchen Faucet", "Hall Bath Faucet")
    for i, u in enumerate(uses(10, 0.6, 30, 81, at=10**6)):
        rec = book.add(u, ctx("Hall Bath" if i % 2 else "Kitchen"))
        assert rec.fixture == (bath.id if i % 2 else kitchen.id)
        assert book.alternatives(rec) == [kitchen.id if i % 2 else bath.id]  # (still offered: the sensor may be wrong)


def test_a_uses_own_rooms_faucet_a_little_out_takes_it_from_a_faucet_of_a_room_no_one_was_in():
    """The house, 2026-12-02 (0.2.36): the primary bathroom's sink uses fell in the gaps of its faucet's many tight parts,
    2.6-3.6 spreads out, and went to a kid's bathroom faucet nobody was in."""
    from flowprint_engine.fixtures import JOIN, ROOM_JOIN, Fixture, Part, fingerprint

    book = Book()
    hall = Fixture("f1", "Hall Bath Faucet", "faucet", [Part(fingerprint(0.6 * GPM, 30))], confirmed=True)
    kid = Fixture("f2", "Kid Bath Faucet", "faucet", [Part(fingerprint(0.75 * GPM, 30), (1.0, 1.0))], confirmed=True)
    book.fixtures = {f.id: f for f in (hall, kid)}
    flow = 0.72 * GPM

    def use(i):
        return Use(start=T0 + i * 3600, end=T0 + i * 3600 + 30, flow=flow, peak=flow, volume=flow / 2)

    assert JOIN < hall.distance(fingerprint(flow, 30)) <= ROOM_JOIN and kid.distance(fingerprint(flow, 30)) <= JOIN
    book.add(use(0), ctx("Kid Bath"))
    alone = book.add(use(1), ctx("Hall Bath"))
    both = book.add(use(2), {"room": "Hall Bath", "rooms": "Hall Bath,Kid Bath"})  # (someone in the kid's bathroom too)
    nobody = book.add(use(3), {})
    assert (alone.fixture, both.fixture, nobody.fixture) == (hall.id, kid.id, kid.id)
    far = 0.6 * 1.3 * GPM  # (over 4 spreads out: not the hall faucet's, whatever the room)
    assert book.add(Use(start=T0 + 4 * 3600, end=T0 + 4 * 3600 + 30, flow=far, peak=far, volume=far / 2),
                    ctx("Hall Bath")).fixture == kid.id


def test_habits_are_a_uses_part_of_the_day_its_day_and_the_people_home():
    from flowprint_engine.hints import DAY, PEOPLE, WHEN

    hints = Hints(people=["person.a", "person.b"], timezone="America/New_York")
    a, b = Timeline(), Timeline()
    a.add(T0, "home")
    b.add(T0, "not_home")
    t = 946818000.0  # 2000-01-02 08:00 New York, a Sunday
    assert hints.habits(t, {"person.a": a, "person.b": b}) == {WHEN: "morning", DAY: "weekend", PEOPLE: "1"}
    assert hints.habits(t + 86400 - 3 * 3600, {}) == {WHEN: "early", DAY: "weekday"}  # Monday 05:00, no one said
    assert Hints().habits(t, {}) == {}


def test_what_to_verify_is_the_uses_flowprint_is_least_sure_of():
    from flowprint_engine.hints import WHEN

    book = Book()
    for i, u in enumerate(uses(60, 0.6, 30, 82)):
        book.add(u, {**ctx("Kitchen" if i % 2 else "Hall Bath"), WHEN: "evening" if i % 2 else "morning"})
    book.regroup()
    kitchen, bath = sorted(book.split_by_room(by_kind(book, "faucet").id), key=lambda f: f.name, reverse=True)
    sure = book.add(uses(1, 0.6, 30, 83, at=10**6)[0], {**ctx("Kitchen"), WHEN: "evening"})
    unsure = book.add(uses(1, 0.6, 30, 84, at=10**6 + 600)[0], {})  # (no room said, no time: a coin toss)
    out = book.to_verify(T0 + 10**6 + 3600)
    assert out and out[0][0] is unsure and set(out[0][1]) == {kitchen.id, bath.id}
    assert all(r is not sure for r, _ in out)
    book.relabel(unsure.id, bath.id)
    assert all(r is not unsure for r, _ in book.to_verify(T0 + 10**6 + 3600))
    assert book.habits(kitchen.id)[WHEN] == {"evening": 1.0}


def test_a_radars_distance_counts_only_while_its_own_target_is_detected():
    """The house, 2026-11-30: the radar's moving distance read 89 in (the sink) with its moving target clear."""
    from flowprint_engine.hints import SPOTS, SPOTS_EMPTY, SpotHint

    hints = Hints(spots=[SpotHint("sensor.moving_distance", "Kitchen Sink", within=115.0, gate="binary_sensor.moving_target")])
    dist, gate = Timeline(), Timeline()
    dist.add(T0, "89")  # (left over from someone at the sink)
    gate.add(T0, "off")
    lines = {"sensor.moving_distance": dist, "binary_sensor.moving_target": gate}
    assert hints.spot_context(T0 + 100, T0 + 130, lines) == {SPOTS_EMPTY: "Kitchen Sink"}  # (no target: no one)
    gate.add(T0 + 200, "on")
    dist.add(T0 + 200, "142")  # someone at the fridge
    assert hints.spot_context(T0 + 210, T0 + 240, lines) == {SPOTS_EMPTY: "Kitchen Sink"}
    dist.add(T0 + 300, "88")  # and now at the sink
    assert hints.spot_context(T0 + 310, T0 + 340, lines) == {SPOTS: "Kitchen Sink"}
    gate.add(T0 + 400, "unavailable")
    assert hints.spot_context(T0 + 450, T0 + 480, lines) == {}
    assert hints.spot_context(T0 + 450, T0 + 480, {"sensor.moving_distance": dist}) == {}  # (its gate not reporting)


def test_two_spots_on_one_radar_by_their_ranges_the_sink_near_and_the_fridge_past_it():
    from flowprint_engine.hints import SPOTS, SPOTS_EMPTY, SpotHint

    hints = Hints(spots=[SpotHint("sensor.d", "Kitchen Sink", within=100.0, beyond=40.0, gate="binary_sensor.t"),
                         SpotHint("sensor.d", "Fridge", within=160.0, beyond=120.0, gate="binary_sensor.t")])
    d, t = Timeline(), Timeline()
    t.add(T0, "on")
    lines = {"sensor.d": d, "binary_sensor.t": t}
    for at, reading, want in ((0, "89", {SPOTS: "Kitchen Sink", SPOTS_EMPTY: "Fridge"}),
                              (1000, "142", {SPOTS: "Fridge", SPOTS_EMPTY: "Kitchen Sink"}),
                              (2000, "110", {SPOTS_EMPTY: "Fridge,Kitchen Sink"}),  # (between them: neither)
                              (3000, "30", {SPOTS_EMPTY: "Fridge,Kitchen Sink"})):  # (nearer than the sink: neither)
        d.add(T0 + at, reading)
        assert hints.spot_context(T0 + at + 100, T0 + at + 130, lines) == want, reading


def test_a_running_dishwasher_takes_the_fills_shaped_like_its_own_and_an_idle_one_none():
    """0.2.25: the house's dishwasher fill (a 4-minute trickle, its circuit on) had gone to the kitchen faucet's 634 uses."""
    book = Book()
    dw = "sensor.dishwasher_power"
    for u in uses(80, 0.3, 120, 90):  # the sink, sometimes a slow long run
        book.add(u, {**ctx("Kitchen"), dw: "off"})
    for u in uses(6, 0.07, 230, 91, at=10**6):
        book.add(u, {**ctx("Kitchen"), dw: "on"})
    book.regroup()
    faucet = by_kind(book, "faucet")
    book.rename(faucet.id, "Kitchen Faucet")
    other = next(f for f in book.fixtures.values() if f.id != faucet.id)
    book.rename(other.id, "Dishwasher")
    book.set_kind(other.id, "appliance")
    book.appliances = {dw: "Dishwasher"}
    from flowprint_engine.fixtures import Part
    faucet.parts.append(Part(other.parts[0].center, (3.0, 3.0)))  # (the faucet wide enough to fit a trickle too)
    fill = book.add(uses(1, 0.07, 225, 92, at=2 * 10**6)[0], {**ctx("Kitchen"), dw: "on"})
    idle = book.add(uses(1, 0.07, 225, 93, at=2 * 10**6 + 3600)[0], {**ctx("Kitchen"), dw: "off"})
    assert fill.fixture == other.id and idle.fixture == faucet.id


# --- 0.2.26: an appliance's fills, by its power's dips -------------------------------------------------------------------


def dishwasher_power():
    """The house's dishwasher on 2026-11-28 (W): a run, its pump pausing, the dips its fills come in, its heat."""
    line = Timeline()
    for at, w in ((0, 7), (73, 51), (208, 0), (223, 50), (312, 0), (344, 50), (525, 0), (541, 50), (688, 18),
                  (841, 964), (1304, 51), (1453, 965), (2520, 56), (2773, 949), (2893, 57), (3104, 20), (3269, 964),
                  (3884, 56), (4245, 21)):
        line.add(T0 + at, str(w))
    return line


def test_a_fill_is_a_use_shaped_like_one_in_a_dip_of_the_power_or_as_a_run_starts():
    from flowprint_engine.hints import FILL, ApplianceHint

    hints = Hints(appliances=[ApplianceHint("sensor.dw", "Dishwasher", 30.0, 600.0)])
    lines = {"sensor.dw": dishwasher_power()}
    fill = 0.6 * GPM

    def said(at, secs, gpm=0.6):
        return hints.fills(T0 + at, T0 + at + secs, gpm * GPM * secs / 60, lines)

    assert said(732, 72) == {FILL: "sensor.dw"}  # 6:06, in the 2.5-minute dip before the first heat
    assert said(3172, 80) == {FILL: "sensor.dw"}  # the dip before the last heat
    assert said(60, 40) == {FILL: "sensor.dw"}  # as the run starts
    assert said(320, 25) == {}  # (too short)
    assert said(330, 60) == {}  # in a pump's 32 s pause: no fill
    assert said(1000, 60) == {}  # while it heats
    assert said(732, 72, gpm=2.5) == {}  # (a flush's flow: no fill)
    assert said(5000, 60) == {}  # done
    assert fill > 0


def test_a_fill_goes_to_its_appliance_and_a_sink_beside_it_doesnt():
    from flowprint_engine.hints import FILL

    book = Book()
    dw = "sensor.dw"
    for u in uses(80, 0.6, 60, 95):
        book.add(u, {**ctx("Kitchen"), dw: "off"})
    for u in uses(6, 0.07, 230, 96, at=10**6):
        book.add(u, {**ctx("Kitchen"), dw: "on"})
    book.regroup()
    faucet = by_kind(book, "faucet")
    book.rename(faucet.id, "Kitchen Faucet")
    trickle = next(f for f in book.fixtures.values() if f.id != faucet.id)
    book.rename(trickle.id, "Dishwasher")
    book.set_kind(trickle.id, "appliance")
    book.appliances = {dw: "Dishwasher"}
    fill = book.add(uses(1, 0.6, 70, 97, at=2 * 10**6)[0], {**ctx("Kitchen"), dw: "on"})
    assert fill.fixture == faucet.id  # (its power not known yet: as a sink)
    fill.context[FILL] = dw
    assert book.settle_fill(fill) and fill.fixture == trickle.id and len(trickle.parts) == 2
    sink = book.add(uses(1, 0.6, 70, 98, at=2 * 10**6 + 900)[0], {**ctx("Kitchen"), dw: "on"})
    assert sink.fixture == faucet.id  # (the dishwasher running, no dip: the sink)
    book.regroup()
    assert fill.fixture == trickle.id and sink.fixture == faucet.id


# --- 0.2.27 --------------------------------------------------------------------------------------------------------------


def test_no_use_faster_than_a_faucet_can_run_is_a_faucets():
    from flowprint_engine.fixtures import Part

    book = kept_house()  # a kept Hall Bath Toilet (3.0 gal/min) and Kitchen Faucet (0.6)
    faucet = by_kind(book, "faucet")
    toilet = by_kind(book, "toilet")
    faucet.parts.append(Part(toilet.parts[0].center, toilet.parts[0].spread))  # (a faucet that took a flush's shape)
    flush = book.add(uses(1, 3.0, 32, 99, at=5 * 10**6)[0], ctx("Hall Bath"))
    assert flush.fixture == toilet.id
    assert faucet.id not in book.guess_live(3.0 * GPM, 10)


def test_a_regroup_after_the_contexts_change_finds_the_meters_appliance_afresh():
    """The house, 0.2.26: a reread gave every use new contexts and the meter's claims again; a cached "no meter
    fixture" from before them left the washer with 28 of its 228 uses."""
    book = Book()
    key = "sensor.washer_water"
    for u in uses(12, 2.3, 56, 100):
        book.add(u, {})
    book.regroup()
    (laundry,) = book.fixtures.values()
    book.rename(laundry.id, "Laundry")
    book.set_kind(laundry.id, "appliance")
    book.meters = {key}
    book.regroup()  # (no claims yet: the meter has no fixture)
    for r in book.records:
        r.context = {}
    book.claimed(key, {r.id for r in book.records})
    book.regroup()
    assert all(r.fixture == laundry.id for r in book.records)


def test_a_meter_may_claim_a_kept_showers_or_toilets_use_unless_its_bathroom_says_it_was_there():
    """The house, 2026-12-01: two of the washer's 5.4 gal fills ran like a short shower and went to the Master's while
    the house's sensors had people upstairs; the washer's meter counted them and could take neither back. 2026-12-09 to
    12-11 (0.2.37): its fills went to the Master's shower with someone, or no one at all, in the Master but its air
    still, and to its toilet with people only elsewhere; Laundry came to 55-74 % of the meter."""
    book = Book()
    for u in uses(12, 2.3, 480, 70):
        book.add(u, ctx("Master Bath"))
    for u in uses(12, 3.0, 32, 71, at=10**6):
        book.add(u, ctx("Master Bath"))
    book.regroup()
    from flowprint_engine.fixtures import flow_and_duration

    shower = max(book.fixtures.values(), key=lambda f: flow_and_duration(f.parts[0].center)[1])
    toilet = next(f for f in book.fixtures.values() if f.id != shower.id)
    book.rename(shower.id, "Master Bath Shower")
    book.set_kind(shower.id, "shower")
    book.rename(toilet.id, "Master Bath Toilet")
    book.set_kind(toilet.id, "toilet")
    fill = book.add(uses(1, 2.4, 130, 72, at=2 * 10**6)[0], {"rooms": "Upstairs Bath"})
    fill.fixture = shower.id
    # a bathroom whose air Flowprint doesn't read: someone in it, or no room said, keeps its shower's use
    assert not book.not_claimable(fill)  # (someone upstairs, no one in the Master)
    for said in ({"rooms": "Master Bath"}, {"humid": "Master Bath"}, {}):  # (in it, its air, or no room said)
        fill.context = dict(said)
        assert book.not_claimable(fill), said
    # one whose air it reads: only its air keeps it (a shower raises it; a washer's fill, with someone at the sink, not)
    book.humid_rooms = {"Master Bath"}
    for said in ({"rooms": "Upstairs Bath"}, {"rooms": "Master Bath"}, {}):
        fill.context = dict(said)
        assert not book.not_claimable(fill), said
    fill.context = {"rooms": "Master Bath", "humid": "Master Bath"}
    assert book.not_claimable(fill)
    # a toilet's: someone in its bathroom (or its air: a shower there), or no room said, keeps it
    flush = book.uses_of(toilet.id)[0]
    flush.context = {"rooms": "Upstairs Bath"}
    assert not book.not_claimable(flush)
    for said in ({"rooms": "Master Bath"}, {"humid": "Master Bath"}, {}):
        flush.context = dict(said)
        assert book.not_claimable(flush), said
    flush.pinned = True  # (a person put it there)
    flush.context = {"rooms": "Upstairs Bath"}
    assert book.not_claimable(flush)


def test_a_meter_claims_again_as_uses_come_in_each_rise_its_own_first():
    """0.2.37: a use comes to the book when its run ends, often after the washer's meter read it; claimed again then,
    the uses a rise already took come out of its share first, so a rise never takes more than it counted."""
    from flowprint_engine.hints import Timeline, meter_claims

    book = Book()
    t0 = T0 + 10**6
    first = book.add(Use(start=t0 + 60, end=t0 + 210, flow=2.4 * GPM, peak=2.4 * GPM, volume=6.0 * GPM), {})
    line = Timeline()
    for t, gal in ((t0, 10.0), (t0 + 600, 16.6)):
        line.add(t, str(gal))
    assert meter_claims(book.records, line, GPM) == {first.id}
    # the next fill is read at the next reading, but its run ends after it: claimed as it comes, on the second rise
    line.add(t0 + 900, "19.7")  # (3.1 gal)
    late = book.add(Use(start=t0 + 700, end=t0 + 760, flow=3.0 * GPM, peak=3.0 * GPM, volume=3.0 * GPM), {})
    assert meter_claims(book.records, line, GPM, held={first.id}) == {first.id, late.id}
    # a first fill held already isn't counted again: a rise's share is what it counted, less what it holds
    more = book.add(Use(start=t0 + 100, end=t0 + 160, flow=3.0 * GPM, peak=3.0 * GPM, volume=3.0 * GPM), {})
    assert more.id not in meter_claims(book.records, line, GPM, held={first.id, late.id})


def test_a_toilet_flushed_twice_is_its_own_when_only_its_bathroom_has_someone_in_it():
    """0.2.40: on one house the guest bathroom's toilet (1.3 gal in 29 s a flush) ran 2.6 gal in 50-60 s most mornings,
    someone in the guest bathroom only, and went to a toilet candidate no one kept. Two toilets flushed at once, another
    bathroom with someone in it, or the washer running leave such a use where it was."""
    book = Book()
    for u in uses(12, 2.7, 29, 80):
        book.add(u, ctx("Guest Bath"))
    for u in uses(12, 3.4, 48, 81, at=10**6):
        book.add(u, ctx("Master Bath"))
    book.regroup()
    from flowprint_engine.fixtures import flow_and_duration

    guest = min(book.fixtures.values(), key=lambda f: flow_and_duration(f.parts[0].center)[1])
    master = next(f for f in book.fixtures.values() if f.id != guest.id)
    book.rename(guest.id, "Guest Bath Toilet")
    book.set_kind(guest.id, "toilet")
    book.rename(master.id, "Master Bath Toilet")
    book.set_kind(master.id, "toilet")
    book.appliances = {"binary_sensor.washer_running": "Washer"}

    def use(gpm, secs, n):
        return uses(1, gpm, secs, 90 + n, at=2 * 10**6 + n * 3600)[0]

    twice = book.add(use(2.7, 58, 0), {"room": "Guest Bath", "rooms": "Guest Bath,Kitchen"})
    assert twice.fixture == guest.id  # (the kitchen isn't a bathroom)
    for n, (u, said) in enumerate([
        (use(2.7, 58, 1), {"room": "Guest Bath", "rooms": "Guest Bath,Master Bath"}),  # (two bathrooms: two toilets?)
        (use(5.5, 30, 2), {"room": "Guest Bath", "rooms": "Guest Bath"}),  # (two at once: twice the flow)
        (use(2.7, 58, 3), {"room": "Guest Bath", "rooms": "Guest Bath", "binary_sensor.washer_running": "on"}),
        (use(2.7, 58, 4), {}),  # (no one seen)
    ]):
        rec = book.add(u, said)
        assert rec.fixture not in (guest.id, master.id), said
    single = book.add(use(2.7, 29, 5), {"room": "Guest Bath", "rooms": "Guest Bath,Master Bath"})
    assert single.fixture == guest.id  # (one flush: as before)
    book.regroup()
    assert twice.fixture == guest.id and single.fixture == guest.id


def test_a_shower_started_at_the_tub_spout_is_no_bath():
    """0.2.41: on one house a shower ran at the tub spout (3.3 gal/min) for two minutes, then at the head's 2.3; its mean
    fit the kept bath better than the shower. A tub fills at one rate: a use whose peak ran past BATH_STEADY times its
    mean, that the room's shower fits too, is the shower's. A dog washed in the tub, on and off, fits no shower."""
    book = Book()
    for n, secs in enumerate((250, 400, 600)):
        for u in uses(5, 2.3, secs, 70 + n, at=n * 10**5):
            book.add(u, ctx("Primary Bath", humid="Primary Bath"))
    book.regroup()
    (shower,) = book.fixtures.values()
    book.rename(shower.id, "Primary Bath Shower")
    book.set_kind(shower.id, "shower")
    tub = book.add(uses(1, 3.4, 466, 71, at=10**6)[0], ctx("Primary Bath", humid="Primary Bath"))
    bath = book.taught(tub.id, None, "Primary Bath Bath", "bath")
    top_off = book.add(uses(1, 3.4, 200, 72, at=2 * 10**6)[0], ctx("Primary Bath", humid="Primary Bath"))
    assert top_off.fixture == bath.id  # (a steady fill: as before)
    u = uses(1, 3.0, 256, 73, at=3 * 10**6)[0]
    u.peak = 3.4 * GPM
    warmed = book.add(u, ctx("Primary Bath", humid="Primary Bath"))
    assert warmed.fixture == shower.id
    # (a hall bath's tub, used on and off to wash a dog, its shower nowhere near: still the bath)
    hall_tub = book.taught(book.add(uses(1, 2.1, 60, 75, at=5 * 10**6)[0], ctx("Hall Bath")).id, None,
                           "Hall Bath Bath", "bath")
    book.taught(book.add(uses(1, 0.96, 74, 76, at=6 * 10**6)[0], ctx("Hall Bath")).id, None, "Hall Bath Shower",
                "shower")
    dog = uses(1, 1.8, 370, 77, at=7 * 10**6)[0]
    dog.peak = 5.1 * GPM
    dog_bath = book.add(dog, ctx("Hall Bath", humid="Hall Bath"))
    assert dog_bath.fixture == hall_tub.id
    book.regroup()
    assert warmed.fixture == shower.id and top_off.fixture == bath.id and dog_bath.fixture == hall_tub.id


def test_two_showers_at_once_are_told_apart_by_shape_not_by_the_room_last_seen():
    """0.2.42: on one house two showers ran at once, both bathrooms' humidity rising. The second, right on its own
    shower's shape, went to the other bathroom's, which had a slow shape of its own nearby: the room someone was seen in
    last had decided. With one room's humidity only, that room still decides."""
    book = Book()
    for u in uses(12, 1.4, 860, 80):
        book.add(u, ctx("Hall Bath", humid="Hall Bath"))
    book.regroup()
    (hall,) = book.fixtures.values()
    book.rename(hall.id, "Hall Bath Shower")
    book.set_kind(hall.id, "shower")
    slow = book.add(uses(1, 1.25, 760, 81, at=10**6)[0], ctx("Primary Bath", humid="Primary Bath"))
    primary = book.taught(slow.id, None, "Primary Bath Shower", "shower")
    both = {"room": "Primary Bath", "rooms": "Hall Bath,Primary Bath"}
    at_once = book.add(uses(1, 1.4, 860, 83, at=3 * 10**6)[0], {**both, "humid": "Hall Bath,Primary Bath"})
    assert primary.distance(at_once.point) <= 2.5  # (it fits both showers)
    alone = book.add(uses(1, 1.4, 860, 84, at=4 * 10**6)[0], {**both, "humid": "Primary Bath"})
    assert at_once.fixture == hall.id
    assert alone.fixture == primary.id
