"""Leaks: the five checks, on made-up flows and uses."""

from __future__ import annotations

import random

import pytest
import traces
from flowprint_engine import GPM, Book, LeakSettings, LeakWatch, Live, Splitter, Use

T0 = 946684800.0  # 2000-01-01 00:00 UTC
NOON = T0 + 12 * 3600


def made(n, gpm, secs, start, gap, seed=1, wobble=0.04):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        flow = gpm * GPM * rng.uniform(1 - wobble, 1 + wobble)
        dur = secs * rng.uniform(1 - wobble, 1 + wobble)
        t = start + i * gap
        out.append(Use(start=t, end=t + dur, flow=flow, peak=flow, volume=flow * dur / 60))
    return out


def house():
    """A book with a toilet and a shower, each kept."""
    book = Book()
    for u in made(15, 3.0, 32, NOON, 3600) + made(15, 2.2, 480, NOON + 600, 7200, seed=2):
        book.add(u, {"rooms": "Hall Bath"})
    book.regroup()
    return book


def watch(book=None, **kw):
    return LeakWatch(book or Book(), LeakSettings(**kw))


# --- while water runs ------------------------------------------------------------------------------------------------


def test_water_that_never_stops_is_continuous_then_certain_and_ends_with_the_flow():
    w = watch()
    run = Live(start=T0, level=8.0, level_since=T0 + 3000)
    assert w.live(T0 + 3500, run) == []
    (a,) = w.live(T0 + 3600, run)
    assert a.kind == "continuous" and not a.certain
    w.live(T0 + 7200, run)
    assert w.active["continuous"].certain
    w.live(T0 + 7300, None)
    assert "continuous" not in w.active


def test_a_trickle_that_never_stops_is_low_flow():
    w = watch()
    run = Live(start=T0, level=0.5, level_since=T0)
    assert w.live(T0 + 1700, run) == []
    (a,) = w.live(T0 + 1800, run)
    assert a.kind == "low_flow"
    w.live(T0 + 1900, Live(start=T0, level=6.0, level_since=T0 + 1850))
    assert "low_flow" not in w.active


def test_a_toilets_flow_running_fifteen_minutes_is_too_long():
    w = watch(house())
    toilet_flow = 3.0 * GPM
    run = Live(start=NOON, level=toilet_flow, level_since=NOON)
    assert w.live(NOON + 800, run) == []
    (a,) = w.live(NOON + 920, run)
    assert a.kind == "too_long"


def test_a_long_use_the_house_has_had_before_isnt_too_long():
    book = house()
    (u,) = made(2, 1.4, 840, NOON + 10**6, 86400)[:1]  # a low-flow shower, 14 min, twice: no fixture yet
    book.add(u)
    w = watch(book)
    run = Live(start=NOON, level=1.4 * GPM, level_since=NOON)
    assert w.live(NOON + 1000, run) == []
    assert [a.kind for a in w.live(NOON + 1300, run)] == ["too_long"]


def test_a_shower_isnt_too_long_where_a_toilet_would_be():
    w = watch(house())
    run = Live(start=NOON, level=2.2 * GPM, level_since=NOON)
    assert w.live(NOON + 900, run) == []
    assert [a.kind for a in w.live(NOON + 1700, run)] == ["too_long"]


def test_a_flow_no_fixture_has_is_left_to_continuous():
    w = watch(house())
    assert w.live(NOON + 3000, Live(start=NOON, level=30.0, level_since=NOON)) == []


def test_the_splitter_says_the_flow_now():
    sp = Splitter()
    readings = traces.meter([(0, 600, 7.5), (300, 600, 3.0)], noise=0.1)
    for r in readings:
        if r.t > traces.T0 + 400:
            break
        sp.feed(r)
    live = sp.live(traces.T0 + 400)
    assert live is not None and abs(live.level - 10.5) < 1.0 and abs(live.level_since - (traces.T0 + 300)) < 15


# --- each use --------------------------------------------------------------------------------------------------------


def refills(book, w, n=5, gap=2400, ctx=None, start=T0 + 3600, seed=3, jitter=0.0):
    rng = random.Random(seed)
    out = []
    for i, u in enumerate(made(n, 0.3, 20, start, gap, seed=seed)):
        shift = rng.uniform(-jitter, jitter) * gap if i else 0.0
        u.start += shift
        u.end += shift
        rec = book.add(u, dict(ctx or {}))
        out += w.use(rec)
    return out


def test_the_same_small_use_again_and_again_with_no_one_around_is_refills():
    book = Book()
    w = watch(book)
    (a,) = refills(book, w)
    assert a.kind == "refills" and len(a.uses) == 5


def test_refills_with_someone_in_the_room_are_people():
    book = Book()
    assert refills(book, watch(book), ctx={"rooms": "Hall Bath"}) == []


def test_uneven_small_uses_arent_refills():
    book = Book()
    w = watch(book)
    out = []
    for i, gap in enumerate([0, 300, 6000, 6300, 14000]):
        (u,) = made(1, 0.3, 20, T0 + 3600 + gap, 1, seed=10 + i)
        out += w.use(book.add(u, {}))
    assert out == []


def test_a_named_ice_maker_quiets_refills_but_a_named_toilet_doesnt():
    book = Book()
    for u in made(8, 0.3, 20, T0 - 10**6, 3600 * 7):
        book.add(u, {"rooms": "Kitchen"})
    book.regroup()
    (fx,) = book.fixtures.values()
    book.rename(fx.id, "Ice Maker")
    book.set_kind(fx.id, "small")
    assert refills(book, watch(book)) == []
    book.set_kind(fx.id, "toilet")
    assert [a.kind for a in refills(book, watch(book), start=T0 + 10**5)] == ["refills"]


def big(at, ctx=None):
    (u,) = made(1, 2.5, 400, at, 1)  # 2.5 gal/min for 400 s: about 17 gal
    return u, ctx or {}


@pytest.mark.parametrize(("hour", "away", "flagged"), [(2, False, True), (12, False, False), (12, True, True)])
def test_a_big_use_in_the_quiet_hours_or_while_away_is_unusual(hour, away, flagged):
    book = Book()
    w = watch(book)
    u, ctx = big(T0 + hour * 3600)
    kinds = [a.kind for a in w.use(book.add(u, ctx), away=away)]
    assert kinds == (["unusual"] if flagged else [])


def test_a_big_use_while_an_appliance_runs_isnt_unusual():
    book = Book()
    u, ctx = big(T0 + 2 * 3600, {"sensor.laundry_power": "on"})
    assert watch(book).use(book.add(u, ctx)) == []


def test_a_kept_irrigation_fixtures_night_run_isnt_unusual():
    book = Book()
    for i in range(8):
        u, _ = big(T0 - 10**6 + i * 86400)
        book.add(u, {})
    book.regroup()
    (fx,) = book.fixtures.values()
    book.rename(fx.id, "Sprinklers")
    book.set_kind(fx.id, "irrigation")
    u, ctx = big(T0 + 2 * 3600)
    assert watch(book).use(book.add(u, ctx)) == []


def test_quiet_hours_are_the_houses_local_hours():
    book = Book()
    u, ctx = big(T0 + 7 * 3600)  # 07:00 UTC is 02:00 in New York
    assert [a.kind for a in watch(book, timezone="America/New_York").use(book.add(u, ctx))] == ["unusual"]


def test_an_unusual_alert_holds_then_ends_on_its_own():
    book = Book()
    w = watch(book, hold_s=3600)
    u, ctx = big(T0 + 2 * 3600)
    w.use(book.add(u, ctx))
    assert "unusual" in w.active
    w.live(u.end + 3700, None)
    assert "unusual" not in w.active


# --- 0.2.17: a toilet's top-ups, however the meter shows them ----------------------------------------------------------


def test_a_toilets_top_ups_are_refills_though_the_meter_smears_some_and_one_was_kept_as_a_faucet():
    """The house, 2026-11-30: 0.14 gal every ~10 minutes after a flush, a 4 s burst or a 90 s trickle, the fridge's
    circuit always on, a room active now and then; the bursts kept as "Faucet 2"."""
    book = Book()
    for u in made(10, 3.0, 32, T0 - 10**6, 3600 * 5):  # the Master toilet, kept
        book.add(u, {})
    book.regroup()
    (toilet,) = book.fixtures.values()
    book.rename(toilet.id, "Master Bath Toilet")
    book.add(made(1, 3.0, 32, T0, 0, seed=4)[0], {})  # its flush, just before
    w = watch(book)
    gal = 0.14 * GPM
    out, faucet = [], None
    for i in range(7):
        t = T0 + 600 + i * 610
        secs = 4 if i % 2 == 0 else 90
        rec = book.add(Use(start=t, end=t + secs, flow=gal / secs * 60, peak=gal / secs * 60, volume=gal),
                       {"sensor.fridge_power": "on", **({"rooms": "Kitchen"} if i == 3 else {})})
        if i == 0:  # (the bursts' fixture, kept as a faucet)
            faucet = book.fixtures.get(rec.fixture) or None
        out += w.use(rec)
    (a,) = out
    assert a.kind == "refills" and a.fixture == toilet.id and len(a.uses) >= 5
    assert "after Master Bath Toilet flushed" in a.text and "0.14 gal" in a.text, a.text
    assert faucet is None or not faucet.confirmed


def test_top_ups_of_a_kept_ice_maker_or_with_people_around_are_not_refills():
    book = Book()
    for u in made(8, 0.3, 20, T0 - 10**6, 3600 * 7):
        book.add(u, {})
    book.regroup()
    (fx,) = book.fixtures.values()
    book.rename(fx.id, "Ice Maker")
    book.set_kind(fx.id, "small")
    assert refills(book, watch(book), gap=600) == []
    other = Book()
    assert refills(other, watch(other), gap=600, ctx={"rooms": "Kitchen"}) == []


# --- 0.2.31: a leak's top-ups are no fixture's, and the flush that stops them names the toilet ---------------------------


def top_up(book, w, t, secs, gal, ctx=None):
    flow = gal * GPM / secs * 60
    return book.add(Use(start=t, end=t + secs, flow=flow, peak=flow, volume=gal * GPM), dict(ctx or {})), w


def test_a_leaking_toilets_top_ups_cut_in_two_leave_the_faucet_and_its_flush_that_stops_them_names_it():
    """The house, 2026-12-01: from 9:05 AM a toilet topped itself up every 4-5 minutes, each a 30 s trickle of 0.03 gal
    then 0.18 gal, a hundred times, until the Master's flush at 5:28 PM. The top-ups went to a bedroom bathroom's faucet (it ran
    like them), and the alert, from no flush it could see, named that faucet."""
    book = Book()
    for u in made(10, 3.0, 32, T0 - 10**6, 3600 * 5):  # the Master toilet, kept
        book.add(u, {"rooms": "Master Bath"})
    for u in made(20, 0.55, 20, T0 - 10**6 + 1800, 3600 * 3, seed=2):  # a bedroom bathroom's faucet: a 0.18 gal rinse
        book.add(u, {"rooms": "Kid Bath"})
    book.regroup()
    toilet = next(f for f in book.fixtures.values() if f.kind == "toilet")
    faucet = next(f for f in book.fixtures.values() if f.id != toilet.id)
    book.rename(toilet.id, "Master Bath Toilet")
    book.rename(faucet.id, "Kid Bath Faucet")
    w = watch(book)
    out, trickles, tops = [], [], []
    for i in range(14):
        t = T0 + i * 270
        rec, _ = top_up(book, w, t, 30, 0.03)
        trickles.append(rec)
        out += w.use(rec)
        rec, _ = top_up(book, w, t + 45, 20, 0.18)
        tops.append(rec)
        out += w.use(rec)
    end = T0 + 14 * 270
    flush = book.add(made(1, 3.0, 32, end, 0, seed=5)[0], {"rooms": "Master Bath"})
    assert flush.fixture == toilet.id
    out += w.use(flush)
    later = book.add(made(1, 0.55, 20, end + 3600, 0, seed=6)[0], {})  # (an hour on: someone rinses)
    out += w.use(later)
    (a,) = [x for x in out if x.kind == "refills"]
    assert all(r.context.get("refill") == "on" and r.fixture is None for r in tops[3:]), [r.fixture for r in tops]
    assert sum(r.context.get("refill") == "on" for r in trickles) >= 10
    assert a.fixture == toilet.id and "They stopped when Master Bath Toilet flushed" in a.text, a.text
    assert "0.21 gal draw" in a.text  # (one top-up: both halves)
    assert "refill" not in later.context and later.fixture == faucet.id  # (the episode has stopped)
    book.regroup()
    assert faucet.id not in {r.fixture for r in tops[3:] + trickles[3:]} and later.fixture == faucet.id
    for f in book.fixtures.values():  # (a candidate of their own, at most: for an ice maker to be kept as one)
        if not f.confirmed:
            assert all(r.context.get("refill") == "on" for r in book.uses_of(f.id))


def test_a_night_marks_an_episode_an_alert_lost_and_an_ice_makers_top_ups_can_still_be_kept_as_one():
    """An alert open when Home Assistant restarts is gone, and its top-ups with it: each night replays the book and
    marks them. Marked top-ups crowd only among themselves, so an ice maker the alert caught still shows up as a
    candidate to keep as Small use, which quiets it."""
    from flowprint_engine.leaks import mark_refills

    book = Book()
    for u in made(20, 0.55, 20, T0 - 10**6, 3600 * 3, seed=2):  # a faucet that runs like the top-ups
        book.add(u, {"rooms": "Kitchen"})
    book.regroup()
    (faucet,) = book.fixtures.values()
    book.rename(faucet.id, "Kitchen Faucet")
    tops = [book.add(u, {}) for u in made(12, 0.5, 21, T0, 600, seed=7)]  # (no alert saw them)
    assert any(r.fixture == faucet.id for r in tops)
    assert mark_refills(book, LeakSettings()) >= 10
    book.regroup()
    assert faucet.id not in {r.fixture for r in tops}
    (cand,) = [f for f in book.fixtures.values() if not f.confirmed]
    assert {r.id for r in book.uses_of(cand.id)} <= {r.id for r in tops} and cand.name == "Top-ups"  # (top-ups only)
    from flowprint_engine import recommend

    rec = recommend(book, cand.id)
    assert rec.confidence == "low" and "toilet" in " ".join(rec.reasons)  # (never kept with the sure ones)
    book.rename(cand.id, "Ice Maker")
    book.set_kind(cand.id, "small")
    book.regroup()
    assert all(r.fixture == cand.id for r in tops if r.context.get("refill"))
    more = [book.add(u, {}) for u in made(6, 0.5, 21, T0 + 86400, 600, seed=8)]
    assert all(r.fixture == cand.id for r in more)
    w = watch(book)
    assert [a for r in more for a in w.use(r)] == []  # (kept as an ice maker: quiet)
