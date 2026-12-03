"""The splitter on made-up traces drawn the way a Droplet draws them."""

from __future__ import annotations

import pytest
import traces
from flowprint_engine import Reading, Splitter, split
from flowprint_engine.samples import LOST_S, per_second, spread


def runs_of(uses, **kw):
    sp = Splitter()
    out = [run for r in traces.meter(uses, **kw) if (run := sp.feed(r))]
    assert not sp.running
    return out


def one_run(uses, **kw):
    runs = runs_of(uses, **kw)
    assert len(runs) == 1
    return runs[0]


def by_start(run):
    return sorted(run.uses, key=lambda u: u.start)


def near(value, want, share=0.1):
    return abs(value - want) <= share * want


# --- one use ---------------------------------------------------------------------------------------------------------


def test_a_flush_is_one_use_without_the_meters_ramp():
    run = one_run([(0, 30, 12.0)], noise=0.15)
    (u,) = run.uses
    assert near(u.flow, 12.0) and abs(u.duration - 30) <= 4
    assert not u.overlapped and not u.small
    # The meter's ramp after the close is the flush's water, not more time.
    assert run.end - u.end > 40
    assert u.volume == pytest.approx(run.volume)


def test_a_shower_is_one_use_through_its_noise():
    (u,) = one_run([(0, 480, 7.5)], noise=0.25).uses
    assert near(u.flow, 7.5) and abs(u.duration - 480) <= 6


def test_a_sip_too_small_for_a_step_is_the_whole_run():
    run = one_run([(0, 3, 0.8)])
    (u,) = run.uses
    assert u.small and u.volume == pytest.approx(run.volume)


def test_two_quick_sips_lost_in_the_meters_ramp_are_one_small_use():
    run = one_run([(0, 2, 1.0), (20, 22, 0.7)])
    (u,) = run.uses
    assert u.small and u.volume == pytest.approx(run.volume)


def test_a_faucet_turned_up_is_one_adjusted_use():
    (u,) = one_run([(0, 60, 3.0), (60, 120, 3.8)], noise=0.1).uses
    assert u.adjusted and abs(u.duration - 120) <= 6


def test_a_faucet_turned_down_is_one_adjusted_use():
    (u,) = one_run([(0, 60, 6.0), (60, 120, 3.0)], noise=0.1).uses
    assert u.adjusted and abs(u.duration - 120) <= 6
    assert 3.0 < u.flow < 6.0


def test_a_shower_turned_down_by_about_its_own_flow_is_still_running():
    """The house, 2026-12-01: a shower started at 4.0 gal/min and turned down to 1.4 for eight minutes. The fall was
    within MATCH of the shower's own flow, so it closed, and the eight minutes went to a 40 s use (20 gal/min)."""
    run = one_run([(0, 40, 15.3), (40, 520, 5.4)], noise=0.1)
    (u,) = run.uses
    assert u.adjusted and abs(u.duration - 520) <= 8
    assert u.volume == pytest.approx(run.volume)
    assert u.volume / u.duration * 60 < 1.3 * u.peak


# --- overlaps --------------------------------------------------------------------------------------------------------


def test_a_flush_on_top_of_a_faucet_is_two_uses():
    faucet, flush = by_start(one_run([(0, 480, 3.1), (240, 268, 10.5)], noise=0.15))
    assert near(faucet.flow, 3.1) and abs(faucet.duration - 480) <= 6
    assert near(flush.flow, 10.5) and abs(flush.duration - 28) <= 4
    assert faucet.overlapped and flush.overlapped


def test_a_flush_during_a_shower_closes_the_flush_not_the_shower():
    shower, flush = by_start(one_run([(0, 600, 7.5), (100, 130, 11.0)], noise=0.2))
    assert abs(shower.duration - 600) <= 8 and near(shower.flow, 7.5)
    assert abs(flush.duration - 30) <= 4 and near(flush.flow, 11.0)


def test_a_sink_during_a_shower_is_its_own_use_not_the_shower_turned_up():
    shower, sink = by_start(one_run([(0, 600, 5.4), (300, 420, 2.65)], noise=0.03))
    assert abs(shower.duration - 600) <= 8 and near(shower.flow, 5.4) and not shower.adjusted
    assert abs(sink.duration - 120) <= 6 and near(sink.flow, 2.65, 0.15)


# --- a run explained as a whole (0.2.35) -----------------------------------------------------------------------------
# (Drawn with the Droplet's own steadiness, about 0.03 L/min: noisier, the meter's settling ramp goes unseen.)

# The house, 2026-12-02, 18:48-19:13, drawn again: a daughter's shower opened at 0.93 gal/min and turned up at 70 s to
# 1.43 (the meter reading 2.36 first and easing down over a minute), toilet work (a refill, then test flushes on top)
# while it ran, and a sink near its end, the shower turned down as the sink closed. The pairing rise by rise had made
# the turn-up a second use, closed it with the toilet's swing, and left the shower 19 of its 33 gal: layers of 0.56
# and 0.76 gal/min went to faucets.
EVENING = [
    (0, 1420, 3.5), (70, 1345, 1.9), (70, 82, 2.5), (82, 126, 0.8), (1345, 1420, 0.4),  # the shower
    (450, 612, 2.9), (488, 612, 8.4), (488, 504, 1.7),  # toilet work
    (1225, 1345, 2.65),  # a sink
]


def test_a_shower_turned_up_while_other_water_comes_and_goes_is_one_use():
    """(When the sink closes the flow falls by more than the sink's own: one of the two turned as the other stopped.
    The meter can't say which; the shower may end there, the sink's water easing up as pressure does.)"""
    run = one_run(EVENING, noise=0.03)
    shower = max(run.uses, key=lambda u: u.volume)
    wanted = sum((b - a) * f for a, b, f in EVENING[:5]) / 60
    assert abs(shower.start - run.start) <= 4 and min(abs(shower.duration - 1420), abs(shower.duration - 1345)) <= 10
    assert near(shower.volume, wanted, 0.08) and shower.adjusted
    rest = [u for u in run.uses if u is not shower]
    toilet = [u for u in rest if 440 <= u.start - run.start <= 500]
    sink = [u for u in rest if abs(u.start - run.start - 1225) <= 6]
    assert toilet and max(u.end for u in toilet) - run.start == pytest.approx(612, abs=10)
    assert near(sum(u.volume for u in toilet), sum((b - a) * f for a, b, f in EVENING[5:8]) / 60, 0.15)
    assert len(sink) == 1 and min(abs(sink[0].duration - 120), abs(sink[0].duration - 195)) <= 10
    assert len(run.uses) <= 4  # (the toilet work as one use or two; nothing else)


def test_two_showers_and_a_flush_at_once_are_three_uses():
    """The house, 2026-11-19: a shower, a flush, and a second shower opened under the flush; the first shower's close
    lets the second's flow ease up (its pressure back)."""
    run = one_run([(0, 219, 9.2), (68, 103, 9.5), (91, 219, 3.8), (219, 540, 5.3)], noise=0.03)
    a, flush, b = by_start(run)
    assert abs(a.duration - 219) <= 8 and near(a.flow, 9.2)
    assert abs(flush.duration - 35) <= 6
    assert abs(b.start - run.start - 91) <= 6 and abs(b.end - run.start - 540) <= 8


def test_a_shower_started_hard_and_turned_down_with_a_flush_on_top_is_two_uses():
    """The house's upstairs shower, most mornings: on at 4.3 gal/min, down to 1.4 within a minute."""
    shower, flush = by_start(one_run([(0, 34, 11.0), (0, 600, 5.3), (290, 320, 9.6)], noise=0.03))
    assert abs(shower.duration - 600) <= 10 and shower.adjusted
    assert abs(flush.duration - 30) <= 5 and near(flush.flow, 9.6)


def test_the_meters_settling_toward_a_running_faucet_is_not_a_use():
    run = one_run([(0, 300, 3.0), (60, 90, 12.0)], noise=0.1)
    assert len(run.uses) == 2


def test_a_perfectly_steady_flow_to_the_end_is_a_use_not_a_ramp():
    (u,) = one_run([(0, 600, 0.45)]).uses
    assert not u.small and abs(u.duration - 600) <= 8 and near(u.flow, 0.45)


def test_two_flushes_apart_are_two_runs():
    a, b = runs_of([(0, 30, 12.0), (300, 330, 10.0)], noise=0.15)
    assert len(a.uses) == len(b.uses) == 1
    assert near(a.uses[0].flow, 12.0) and near(b.uses[0].flow, 10.0)


@pytest.mark.parametrize(
    "uses",
    [
        [(0, 30, 12.0)],
        [(0, 480, 3.1), (240, 268, 10.5)],
        [(0, 600, 7.5), (100, 130, 11.0), (300, 330, 12.0)],
        [(0, 60, 6.0), (60, 120, 3.0)],
        [(0, 200, 2.0), (50, 150, 5.0), (80, 110, 10.0)],
    ],
)
def test_the_uses_liters_add_up_to_the_meters(uses):
    for run in runs_of(uses, noise=0.2):
        assert sum(u.volume for u in run.uses) == pytest.approx(run.volume)
        assert all(u.volume > 0 for u in run.uses)


# --- readings --------------------------------------------------------------------------------------------------------


def test_a_reports_samples_are_spread_over_the_seconds_before_it():
    pts = list(spread([Reading(100.0, 0.0), Reading(104.0, 1.0), Reading(104.001, 2.0), Reading(104.002, 3.0)]))
    assert [round(p.t, 2) for p in pts] == [100.0, 101.33, 102.67, 104.0]
    assert [p.flow for p in pts] == [0.0, 1.0, 2.0, 3.0]


def test_a_value_holds_until_the_next():
    pts = [Reading(0.0, 1.0), Reading(3.0, 2.0)]
    assert per_second(pts, 0.0, 5.0) == [1.0, 1.0, 1.0, 2.0, 2.0]


def test_a_meter_dropping_off_its_wifi_is_a_gap_not_the_water_stopping():
    """The house, 2026-12-02: a Wi-Fi update took the Droplet off for 55 s in a shower, which ended there as lost and
    went in pieces to two faucets. Back within LOST_S, the run goes on as it was; longer, it ends as lost."""
    sp = Splitter()
    assert sp.feed(Reading(0.0, 5.0)) is None
    assert sp.feed(Reading(60.0, None)) is None and sp.running
    assert sp.feed(Reading(115.0, 5.0)) is None
    run = sp.feed(Reading(300.0, 0.0))
    assert run is not None and not run.lost and run.end == 300.0 and round(run.volume, 1) == 25.0
    assert sp.feed(Reading(400.0, 5.0)) is None
    sp.feed(Reading(460.0, None))
    run = sp.feed(Reading(400.0 + LOST_S + 200.0, 5.0))
    assert run is not None and run.lost and run.end == 400.0 + LOST_S


def test_a_sensor_silent_too_long_ends_the_run_as_lost():
    sp = Splitter()
    sp.feed(Reading(0.0, 5.0))
    run = sp.feed(Reading(LOST_S + 100.0, 0.0))
    assert run is not None and run.lost and run.end == LOST_S


def test_the_same_value_reported_again_keeps_a_steady_run_from_looking_lost():
    sp = Splitter()
    sp.feed(Reading(0.0, 5.0))
    for t in range(300, 3000, 300):
        sp.touch(float(t))
    run = sp.feed(Reading(3000.0, 0.0))
    assert run is not None and not run.lost and run.end == 3000.0


def test_split_takes_one_runs_readings():
    rs = traces.meter([(0, 30, 12.0)])
    run = split(rs[1:-1], rs[-1].t)
    assert len(run.uses) == 1
