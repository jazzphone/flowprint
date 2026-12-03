"""Fixtures: grouping uses that look alike, and keeping what a person says about them."""

from __future__ import annotations

import json
import random

import pytest
from flowprint_engine import GPM, Book, FixtureError, Use, guess_kind
from flowprint_engine.fixtures import JOIN

T0 = 946684800.0  # 2000-01-01


def uses(n, gpm, secs, seed, at=0.0, wobble=0.06):
    """n made-up uses near a flow (gal/min) and duration (s), an hour apart."""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        flow = gpm * GPM * rng.uniform(1 - wobble, 1 + wobble)
        dur = secs * rng.uniform(1 - 2 * wobble, 1 + 2 * wobble)
        start = T0 + at + i * 3600 + rng.uniform(0, 60)
        out.append(Use(start=start, end=start + dur, flow=flow, peak=flow * 1.05, volume=flow * dur / 60))
    return out


def house(book=None):
    """A book with flushes, faucet uses and showers in it."""
    book = book or Book()
    for u in sorted(uses(30, 3.0, 32, 1) + uses(25, 0.6, 30, 2, at=600) + uses(10, 2.2, 480, 3, at=1200),
                    key=lambda u: u.start):
        book.add(u)
    book.regroup()
    return book


def by_kind(book):
    return {f.kind: f for f in book.fixtures.values()}


# --- grouping --------------------------------------------------------------------------------------------------------


def test_flushes_faucets_and_showers_group_apart_and_get_starting_names():
    book = house()
    kinds = by_kind(book)
    assert set(kinds) == {"toilet", "faucet", "shower"}
    assert [len(book.uses_of(kinds[k].id)) for k in ("toilet", "faucet", "shower")] == [30, 25, 10]
    assert kinds["toilet"].name == "Toilet 1" and not kinds["toilet"].confirmed


def test_a_new_use_joins_the_fixture_it_fits():
    book = house()
    rec = book.add(uses(1, 3.05, 31, 9, at=10**6)[0])
    assert rec.fixture == by_kind(book)["toilet"].id


def test_a_use_like_no_fixture_waits_unsorted():
    book = house()
    rec = book.add(uses(1, 8.0, 3000, 9, at=10**6)[0])
    assert rec.fixture is None and rec in book.unsorted()


def test_too_few_alike_uses_are_no_fixture_yet():
    book = Book()
    for u in uses(3, 3.0, 32, 1):
        book.add(u)
    book.regroup()
    assert not book.fixtures and len(book.unsorted()) == 3


def test_a_candidate_keeps_its_id_and_name_through_a_regroup():
    book = house()
    before = {f.kind: (f.id, f.name) for f in book.fixtures.values()}
    for u in uses(5, 3.0, 32, 7, at=10**6):
        book.add(u)
    book.regroup()
    assert {f.kind: (f.id, f.name) for f in book.fixtures.values()} == before


@pytest.mark.parametrize(
    ("gpm", "secs", "kind"),
    [(3.0, 32, "toilet"), (2.2, 480, "shower"), (0.6, 30, "faucet"), (0.05, 90, "small"), (4.0, 600, "bath"),
     (3.0, 2400, "irrigation"), (2.4, 150, "other")],
)
def test_a_fixtures_starting_kind(gpm, secs, kind):
    assert guess_kind(gpm * GPM, secs) == kind


# --- corrections -----------------------------------------------------------------------------------------------------


def test_a_named_fixture_is_kept_through_a_regroup():
    book = house()
    toilet = by_kind(book)["toilet"]
    book.rename(toilet.id, "Hall Toilet")
    book.regroup()
    assert book.fixtures[toilet.id].name == "Hall Toilet" and book.fixtures[toilet.id].confirmed
    assert len(book.uses_of(toilet.id)) == 30


def test_two_fixtures_cant_share_a_name():
    book = house()
    a, b = by_kind(book)["toilet"], by_kind(book)["faucet"]
    book.rename(a.id, "Kitchen")
    with pytest.raises(FixtureError):
        book.rename(b.id, "kitchen")


def test_merged_fixtures_keep_both_parts_through_a_regroup():
    book = house()
    toilet, faucet = by_kind(book)["toilet"], by_kind(book)["faucet"]
    book.merge(toilet.id, faucet.id)
    book.regroup()
    assert faucet.id not in book.fixtures
    assert len(book.uses_of(toilet.id)) == 55 and len(book.fixtures[toilet.id].parts) == 2


def test_a_merged_fixture_splits_back_into_its_parts():
    book = house()
    toilet, faucet = by_kind(book)["toilet"], by_kind(book)["faucet"]
    book.merge(toilet.id, faucet.id)
    a, b = book.split(toilet.id)
    assert a.id == toilet.id
    assert sorted([len(book.uses_of(a.id)), len(book.uses_of(b.id))]) == [25, 30]


def test_one_fixture_that_is_really_two_splits_by_its_uses():
    book = Book()
    for u in uses(20, 3.0, 30, 1) + uses(20, 3.0, 52, 2, at=300):  # two toilets, one filling longer
        book.add(u)
    book.regroup()
    if len(book.fixtures) == 1:
        (fx,) = book.fixtures.values()
        parts = book.split(fx.id)
        assert len(parts) == 2
    assert sorted(len(book.uses_of(f.id)) for f in book.fixtures.values()) == [20, 20]


def test_a_fixture_whose_uses_look_alike_wont_split():
    book = house()
    with pytest.raises(FixtureError):
        book.split(by_kind(book)["toilet"].id)


def test_a_use_moved_by_hand_stays_through_a_regroup():
    book = house()
    toilet, faucet = by_kind(book)["toilet"], by_kind(book)["faucet"]
    rec = book.uses_of(toilet.id)[0]
    book.relabel(rec.id, faucet.id)
    book.regroup()
    assert rec.fixture == faucet.id and rec.pinned


def test_an_ignored_fixture_keeps_its_uses_out_of_the_way():
    book = house()
    faucet = by_kind(book)["faucet"]
    book.ignore(faucet.id)
    book.regroup()
    assert book.fixtures[faucet.id].ignored and len(book.uses_of(faucet.id)) == 25
    assert book.add(uses(1, 0.6, 30, 11, at=10**6)[0]).fixture == faucet.id


# --- keeping ---------------------------------------------------------------------------------------------------------


def test_the_book_round_trips_through_json():
    book = house()
    toilet = by_kind(book)["toilet"]
    book.rename(toilet.id, "Hall Toilet")
    again = Book.from_dict(json.loads(json.dumps(book.to_dict())))
    assert again.to_dict() == book.to_dict()
    assert again.add(uses(1, 3.0, 32, 12, at=10**6)[0]).fixture == toilet.id


def test_old_uses_are_forgotten_and_an_empty_candidate_with_them():
    book = house()
    toilet = by_kind(book)["toilet"]
    book.rename(toilet.id, "Hall Toilet")
    book.prune(T0 + 10**7)
    assert not book.records
    assert list(book.fixtures) == [toilet.id]


def test_a_shower_its_bathroom_s_humidity_names_is_that_bathroom_s_though_run_longer_and_lower():
    """(0.2.34) The house, 2026-12-02: a daughter's shower ran 17 minutes at 0.9 gal/min, her bathroom's humidity rising
    and no other's. Outside her shower's shape, it went to another bathroom's busy faucet, whose looser shape took it."""
    book = Book()
    book.inventory = {"Kid Bath": {"shower": 1, "faucet": 1}, "Hall Bath": {"faucet": 1}}
    for u in uses(12, 1.2, 600, 1, wobble=0.15):  # (her showers: 1.0-1.4 gal/min, 7-13 minutes)
        book.add(u, {"room": "Kid Bath", "rooms": "Kid Bath", "humid": "Kid Bath"})
    rng = random.Random(2)
    for i in range(120):  # (a busy sink, its uses a few seconds to a few minutes)
        flow, secs = rng.uniform(0.3, 1.0) * GPM, rng.uniform(5, 240)
        start = T0 + 86400 * 2 + i * 1800
        book.add(Use(start=start, end=start + secs, flow=flow, peak=flow, volume=flow * secs / 60),
                 {"room": "Hall Bath", "rooms": "Hall Bath"})
    book.regroup()
    shower = max(book.fixtures.values(), key=lambda f: sum(r.duration for r in book.uses_of(f.id)) / len(book.uses_of(f.id)))
    rest = [f for f in book.fixtures.values() if f.id != shower.id]
    for f in rest[1:]:
        book.merge(rest[0].id, f.id)
    book.rename(shower.id, "Kid Bath Shower")
    book.set_kind(shower.id, "shower")
    book.rename(rest[0].id, "Hall Bath Faucet")
    book.set_kind(rest[0].id, "faucet")
    shower = next(f for f in book.fixtures.values() if f.name == "Kid Bath Shower")
    sink = next(f for f in book.fixtures.values() if f.name == "Hall Bath Faucet")
    start = T0 + 86400 * 6
    long_low = Use(start=start, end=start + 17 * 60, flow=0.92 * GPM, peak=0.95 * GPM, volume=0.92 * GPM * 17)
    rec = book.add(long_low, {"room": "Kitchen", "rooms": "Kitchen"})  # (as it ends: no humidity yet)
    assert JOIN < shower.distance(rec.point) <= 5.0
    assert rec.fixture != shower.id
    rec.context["humid"] = "Kid Bath"  # (20 minutes on: her bathroom's humidity rose)
    assert book.settle_humid(rec) and rec.fixture == shower.id
    book.regroup()
    assert rec.fixture == shower.id
    sink_use = book.add(Use(start=start + 300, end=start + 500, flow=0.5 * GPM, peak=0.5 * GPM, volume=0.5 * GPM * 200 / 60),
                        {"room": "Hall Bath", "rooms": "Hall Bath", "humid": "Kid Bath"})
    assert sink_use.fixture == sink.id  # (the sink, while her humidity rose: nowhere near a shower's shape)


def test_a_uses_shape_cost_is_low_near_a_kept_fixture_and_a_wide_part_says_less():
    """(0.2.35) What the splitter weighs a run's ways by: near a kept fixture's narrow part a use is cheap; a part
    spread over every flow (a faucet that gathered odd uses) says little of any one use; with nothing kept, nothing."""
    book = house()
    assert book.shape_cost(3.0 * GPM, 32) is None  # (none kept yet)
    fx = by_kind(book)
    book.confirm(fx["toilet"].id)
    book.confirm(fx["faucet"].id)
    flush, odd = book.shape_cost(3.0 * GPM, 32), book.shape_cost(0.4 * GPM, 1500)
    assert flush < 1.0 < odd
    wide = fx["faucet"].parts[0]
    near_faucet = book.shape_cost(0.6 * GPM, 30)
    wide.spread = (wide.spread[0] * 8, wide.spread[1] * 8)
    assert book.shape_cost(0.6 * GPM, 30) > near_faucet + 3.0
