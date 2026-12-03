"""The splitter: a flow sensor's readings in, separate water uses out.

A run is a stretch of non-zero flow. Within a run the flow is cut into level stretches; a rise is a use starting and a
fall a use ending, and each fall closes the open use whose flow it matches, so a flush on top of a running faucet is two
uses. docs/PLAN.md, step 1, says why each part is the way it is.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import combinations, pairwise
from typing import NamedTuple

from .samples import LOST_S, Reading, per_second, spread

# --- the meter's settling ramp --------------------------------------------------------------------------------------
# After a valve closes the meter drops fast, then ramps down slowly toward the new flow (about 0.04 L/min each second
# on a Droplet). The ramp is the end of a falling stretch, back from its end for as long as no 4 seconds of it fall
# more than this (L/min); the cliff before it is the close itself.
SETTLE_4S = 0.37
STEADY_S = 12
# A ramp lasts at least this long (s) and falls at least this much (L/min).
RAMP_MIN_S = 8
RAMP_MIN_DROP = 0.1
RAMP_END_DROP = 0.02  # into the run's end: two of a Droplet's steps

# --- level stretches ------------------------------------------------------------------------------------------------
# Two stretches differ when their flows differ by this much (L/min), or by this share of the higher one.
MIN_STEP = 0.35
REL_STEP = 0.08
# A stretch is at least this long (s).
MIN_STRETCH_S = 3
# Changes of one sign closer than this (s) are one change ramped over a few seconds.
RAMP_JOIN_S = 16

# --- explaining a run (0.2.35) ---------------------------------------------------------------------------------------
# A run is explained as a whole: every way its changes could be uses opening, turned up or down and closing is a
# decomposition, each scored by what it asks to believe (in nats: the less, the likelier), and the best is kept. With
# one meter, a fixture turned up and another opened look the same when they happen; only the rest of the run tells
# them apart. A beam search keeps the BEAM likeliest ways so far at each change. The costs were set on one house's
# 18 days (tools/split_replay.py): fitted to the uses its hints and levels made plain, kept back a part to check
# them, and chosen where moving any of them by 15% still finds nearly all.
BEAM = 48
# A run of more changes than this (hours of water coming and going) keeps a third as many: it is split in Home
# Assistant's event loop.
LONG_RUN = 120
# Each use (parsimony: fewer, longer uses unless the levels or the shapes say otherwise).
NEW_USE = 7.0
# A use's shape, when the house has kept fixtures: how unlike them it is (Book.shape_cost), at most what a use as far
# as this (fingerprint spreads) from every one costs.
SHAPE_CAP = 3.5
# A use's shape before the house has kept any fixture: what a use's shape costs in a house that has (the median
# over one house's two weeks), so a turn and a new use weigh the same either way.
NO_SHAPE = 1.6
# A use turned up or down: in its first ADJ_EARLY_S (a shower being set: hard, then down to a third) or later, and
# more the more it changed (per unit of the log of its new flow over its old).
ADJ_EARLY_S = 45
ADJ_EARLY = 2.8
ADJ_K_EARLY = 5.0
ADJ_LATE = 6.0
ADJ_K = 8.0
# Turns back the other way, part of the way, within SWING_S of a use's last turn (or its opening) are that turn
# overshooting (a valve opened past where it is left, the meter's own swing): a shower turned up from 0.93 gal/min
# to 1.43 reads 2.36 first, then eases down over a minute. The turn is weighed by where it settles.
SWING_S = 45
SWING_SHARE = 0.55  # (back further, it was no overshoot: something else came and went)
ADJ_SWING = 0.1
# A fall that closes uses whose flows don't quite add up to it: the miss, against the meter's noise (this share of the
# larger, or of the uses left open if less -- they take up the miss -- and this much L/min). More than MATCH of the
# larger is no close at all.
RES_REL = 0.06
RES_MIN = 0.2
MATCH = 0.4
# A fall that closes uses while others run, and doesn't match what it closed: the others take up the miss, as the
# meter's noise or as a turn that came with the close, no more than REST_SHARE of the larger. Their water easing
# back up as the pressure returns costs COINCIDE; turned down at that moment, a turn like any other.
COINCIDE = 0.45
REST_SHARE = 0.45
# Each use more that one fall closes (two valves closed in the same few seconds).
CLOSE_MORE = 0.6
# A close that leaves water flowing for HOLD_S (s) or more with no use open to hold it, this share of the largest it
# closed or more, is no close: the use was turned down (a shower from 4.0 gal/min to 1.4: 35%). Less is the meter's
# slow fade after a close, or a trickle it goes on reading after a sink closes (0.1 of its 0.65 gal/min).
KEEP_SHARE = 0.25
HOLD_S = 20
# Water flowing that no open use holds, beyond the meter's smallest step: each liter of it.
UNHELD = 0.6
# No way through a change: everything open closes there, at this cost.
STUCK = 25.0

# How unlike the fixtures the house kept a use of this flow (L/min) and duration (s) is, in nats (Book.shape_cost); None
# when it kept none.
Shapes = Callable[[float, float], "float | None"]


@dataclass(slots=True)
class Use:
    """One fixture's use of water."""

    start: float  # epoch seconds
    end: float  # when its valve closed (the meter's ramp after that is not part of it)
    flow: float  # L/min, its typical flow while open
    peak: float  # L/min, its highest flow
    volume: float  # liters, its share of the metered water, the ramp after it included
    overlapped: bool = False  # another use ran at the same time
    adjusted: bool = False  # its flow was turned down while it ran
    small: bool = False  # too small to find a step in: the whole run, as the meter drew it

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(slots=True)
class Run:
    """A stretch of non-zero flow, and the uses in it."""

    start: float
    end: float
    volume: float  # liters, as metered
    uses: list[Use] = field(default_factory=list)
    lost: bool = False  # the sensor was lost before the flow reached zero


@dataclass(slots=True)
class Live:
    """A run still open."""

    start: float
    level: float  # L/min, the flow now
    level_since: float  # when the flow last changed to it


class Splitter:
    """Readings in as the sensor reports them; a finished run out when the flow reaches zero."""

    def __init__(self, shapes: Shapes | None = None) -> None:
        self.shapes = shapes  # the house's kept fixtures, as split weighs a use's shape
        self._readings: list[Reading] = []
        self._before: Reading | None = None  # the reading before the run, for spreading its first report
        self._seen = 0.0  # the sensor last reported (a change or the same value again)

    @property
    def running(self) -> bool:
        return bool(self._readings)

    @property
    def run_start(self) -> float | None:
        return self._readings[0].t if self._readings else None

    def touch(self, t: float) -> None:
        """The sensor reported its value again unchanged: still there, still flowing as it was."""
        self._seen = max(self._seen, t)

    def feed(self, reading: Reading) -> Run | None:
        out = None
        last = max(self._readings[-1].t, self._seen) if self._readings else 0.0
        if self._readings and reading.t - last > LOST_S:
            out = self._close(last + LOST_S, lost=True)
        if reading.flow is None:  # (0.2.34) the sensor dropped off (its Wi-Fi): a gap, not the water stopping. The
            # flow holds as it was until it's back, within LOST_S; longer, the run ends as lost, as for a silent sensor
            return out
        self._seen = max(self._seen, reading.t)
        if reading.flow > 0:
            self._readings.append(reading)
            return out
        if self._readings:
            self._readings.append(reading)
            return self._close(reading.t, lost=False)
        self._before = reading
        return out

    def live(self, now: float) -> Live | None:
        """The open run so far: when it started, the flow now (the last level stretch) and since when it has held."""
        if not self._readings:
            return None
        pts = list(spread(self._readings))
        start = pts[0].t
        x = per_second(pts, start, max(now, pts[-1].t + 1))
        if not x:
            return None
        a, _, level = _stretches(settle(x))[-1]
        return Live(start=start, level=level, level_since=start + a)

    def cut(self, t: float) -> Run | None:
        """End the open run here, as if the flow had reached zero, and go on with what still flows as a new run: a
        lesson's water has stopped while something else keeps the meter above zero (its slow fade, an ice maker)."""
        if not self._readings:
            return None
        last = self._readings[-1]
        readings, self._readings = self._readings, []
        run = split(readings, t, lost=False, shapes=self.shapes)
        if last.flow and last.flow > 0:
            self._readings = [Reading(t, last.flow)]
        self._before = None
        return run

    def finish(self, t: float) -> Run | None:
        """Close a run still open (Home Assistant stopping), as lost."""
        return self._close(t, lost=True) if self._readings else None

    def _close(self, end: float, lost: bool) -> Run | None:
        readings, self._readings = self._readings, []
        self._before = Reading(end, 0.0)
        if not readings:
            return None
        return split(readings, end, lost=lost, shapes=self.shapes)


def split(readings: list[Reading], end: float, lost: bool = False, before: Reading | None = None,
          shapes: Shapes | None = None) -> Run:
    """One run's readings (the first non-zero to the zero that ends it, if any) as uses; shapes, the house's kept
    fixtures, when it has any."""
    pts = list(spread(([before] if before else []) + readings))
    if before:
        pts = pts[1:]
    start = pts[0].t
    x = per_second(pts, start, end)
    run = Run(start=start, end=end, volume=sum(x) / 60.0, lost=lost)
    if not x:
        return run
    y = settle(x)
    stretches = _stretches(y)
    # No stretch as high as a step: too small to split, one use as the meter drew it.
    if max(m for _, _, m in stretches) >= MIN_STEP:
        run.uses = _explain(_changes(stretches, len(y)), x, y, start, shapes)
    if not run.uses:
        run.uses = [Use(start=start, end=end, flow=max(x), peak=max(x), volume=run.volume, small=True)]
    return run


def settle(x: list[float]) -> list[float]:
    """The flow with the meter's settling ramps taken out: each ramp is already at the level it settles to."""
    y = list(x)
    n, i = len(x), 0
    while i < n - 1:
        if x[i + 1] > x[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and x[j + 1] <= x[j]:
            j += 1
        k = j
        while k > i and x[k - 1] - x[min(k + 3, j)] <= SETTLE_4S:
            k -= 1
        # A flow that held perfectly steady before the ramp began (longer than a few reports) is a flow, not the
        # ramp. A hold of a report or two is only the meter's cadence.
        flat = k
        while flat < j and x[flat + 1] == x[flat]:
            flat += 1
        if flat - k >= STEADY_S:
            k = flat
        # A ramp into the run's end settles to zero, however little it fell, so long as it fell: a flow that held
        # perfectly steady to the end is a flow, not a ramp.
        at_end = j == n - 1
        if j - k >= RAMP_MIN_S and x[k] - x[j] >= (RAMP_END_DROP if at_end else RAMP_MIN_DROP):
            level = 0.0 if at_end else x[j]
            for m in range(k, j + 1):
                y[m] = level
        i = j + 1
    return y


def _differs(a: float, b: float) -> bool:
    return abs(a - b) >= max(MIN_STEP, REL_STEP * max(a, b))


def _stretches(y: list[float]) -> list[tuple[int, int, float]]:
    """Level stretches (start, end excluded, mean) by binary segmentation."""
    n = len(y)
    pre = [0.0] * (n + 1)
    pre2 = [0.0] * (n + 1)
    for i, v in enumerate(y):
        pre[i + 1] = pre[i] + v
        pre2[i + 1] = pre2[i] + v * v

    def sse(a: int, b: int) -> float:
        s = pre[b] - pre[a]
        return (pre2[b] - pre2[a]) - s * s / (b - a)

    def mean(a: int, b: int) -> float:
        return (pre[b] - pre[a]) / (b - a)

    cuts: list[int] = []
    todo = [(0, n)]
    while todo and len(cuts) < 400:
        a, b = todo.pop()
        whole, best, at = sse(a, b), 0.0, -1
        for k in range(a + MIN_STRETCH_S, b - MIN_STRETCH_S + 1):
            gain = whole - sse(a, k) - sse(k, b)
            if gain > best and _differs(mean(a, k), mean(k, b)):
                best, at = gain, k
        if at > 0:
            cuts.append(at)
            todo += [(a, at), (at, b)]
    bounds = [0] + sorted(cuts) + [n]
    out = [(a, b, mean(a, b)) for a, b in pairwise(bounds)]
    # Neighbors that no longer differ are one stretch.
    merged = [out[0]]
    for a, b, m in out[1:]:
        pa, _, pm = merged[-1]
        if _differs(pm, m):
            merged.append((a, b, m))
        else:
            merged[-1] = (pa, b, mean(pa, b))
    return merged


def _changes(stretches: list[tuple[int, int, float]], n: int) -> list[tuple[int, float]]:
    """The run's level changes (second, change in L/min): a rise at its start, a fall at its end, one per ramp."""
    raw = [(0, stretches[0][2])]
    for (_, b, m), (_, _, m2) in pairwise(stretches):
        raw.append((b, m2 - m))
    raw.append((n, -stretches[-1][2]))
    # A joined rise is at its first part (when the water started); a joined fall at its biggest (the valve closing,
    # not the flow's wobble before it). (0.2.35) Later, a rise still joins while each part comes within RAMP_JOIN_S of
    # the one before and is no more than half the rise so far: the meter ramping up to a slow-opened shower over half
    # a minute (0.19, 0.41, 0.57, 0.75, 0.93 gal/min), not a second flush 17 s after the first.
    out: list[tuple[int, float, float]] = []  # (second, change, biggest part)
    last = 0  # the last part's second
    for at, d in raw:
        if abs(d) < 1e-9:
            continue
        ramp = d > 0 and out and at - last < RAMP_JOIN_S and d <= out[-1][1] / 2
        if out and (out[-1][1] > 0) == (d > 0) and (at - out[-1][0] < RAMP_JOIN_S or ramp) and at != n:
            pat, pd, big = out[-1]
            if d < 0 and abs(d) > big:
                pat, big = at, abs(d)
            out[-1] = (pat, pd + d, big)
        else:
            out.append((at, d, abs(d)))
        last = at
    return [(at, d) for at, d, _ in out]


class _U(NamedTuple):
    """A use while a run is explained: when it opened, its flow from each change on, whether it was turned, and its
    last turn (its opening, the first): when, by how much, and how far it has swung back since."""

    start: int
    levels: tuple[tuple[int, float], ...]
    adjusted: bool = False
    turn_at: int = 0
    turn: float = 0.0
    swung: float = 0.0
    turn_from: float = 0.0  # its flow before its last turn (0: its opening)
    turn_k: float = 0.0  # what each unit of that turn cost (ADJ_K_EARLY or ADJ_K)

    @property
    def level(self) -> float:
        return self.levels[-1][1]

    def swing(self, at: int, level: float) -> bool:
        """A turn back the other way within SWING_S of the last, by no more than SWING_SHARE of it all told: that turn
        overshooting."""
        back = self.swung + level - self.level
        return at - self.turn_at <= SWING_S and back * self.turn < 0 and abs(back) <= SWING_SHARE * abs(self.turn)

    def to(self, at: int, level: float, adjusted: bool = True) -> _U:
        levels = (*self.levels, (at, level))
        if not adjusted:
            return self._replace(levels=levels)
        if self.swing(at, level):
            return self._replace(levels=levels, adjusted=True, swung=self.swung + level - self.level)
        return self._replace(levels=levels, adjusted=True, turn_at=at, turn=level - self.level, swung=0.0,
                             turn_from=self.level,
                             turn_k=ADJ_K_EARLY if at - self.start <= ADJ_EARLY_S and level < self.level else ADJ_K)


class _Way(NamedTuple):
    """One way to explain a run so far: what it asks to believe, the uses open and the uses closed (and when)."""

    cost: float
    open: tuple[_U, ...]
    done: tuple[tuple[_U, int], ...]


def _explain(changes: list[tuple[int, float]], x: list[float], y: list[float], t0: float,
             shapes: Shapes | None) -> list[Use]:
    """The run's uses: of the ways its changes could be uses opening, turning and closing, the likeliest."""
    n = len(x)
    shape_memo: dict[tuple[int, int, float], float] = {}

    def shape(u: _U, end: int) -> float:
        if shapes is None or end <= u.start:
            return NO_SHAPE
        flow = _mean(u, end)
        key = (u.start, end, round(flow, 2))
        if key not in shape_memo:
            c = shapes(flow, end - u.start)
            shape_memo[key] = NO_SHAPE if c is None else min(max(c, 0.0), SHAPE_CAP ** 2 / 2)
        return shape_memo[key]

    ways = [_Way(0.0, (), ())]
    width = BEAM if len(changes) <= LONG_RUN else BEAM // 3
    flowing = 0.0
    for k, (at, d) in enumerate(changes):
        flowing += d
        held = (changes[k + 1][0] if k + 1 < len(changes) else n) - at
        best: dict[tuple, _Way] = {}
        for way in ways:
            for nxt in _moves(way, at, d, n, flowing, held, shape):
                unheld = flowing - sum(u.level for u in nxt.open) - MIN_STEP  # (no use holds it till the next change)
                if unheld > 0 and at < n:
                    nxt = nxt._replace(cost=nxt.cost + UNHELD * unheld * held / 60)
                key = tuple(sorted((u.start, round(u.level, 1)) for u in nxt.open))
                if key not in best or nxt.cost < best[key].cost:
                    best[key] = nxt
        ways = sorted(best.values(), key=lambda w: w.cost)[:width]
    ends = [(w.cost + sum(shape(u, n) for u in w.open) + CLOSE_MORE * max(len(w.open) - 1, 0),
             (*w.done, *((u, n) for u in w.open))) for w in ways]
    _, done = min(ends, key=lambda e: e[0])
    uses = sorted(((u, end) for u, end in done if end > u.start), key=lambda ue: ue[0].start)
    if not uses:
        return []
    opens = [_Open(start=u.start, level=u.level, levels=list(u.levels), adjusted=u.adjusted, end=end)
             for u, end in uses]
    return _uses(opens, x, y, t0)


def _moves(way: _Way, at: int, d: float, n: int, flowing: float, held: int, shape) -> list[_Way]:
    """Each way a change could go from here: a rise opens a use or turns one up; a fall turns one down, or closes one
    or more (the rest of the water, if any, turning another down or up)."""
    cost, open_, done = way
    if d > 0:
        if at >= n:
            return [way]
        out = [_Way(cost + NEW_USE, (*open_, _U(at, ((at, d),), turn_at=at, turn=d)), done)]
        for i, u in enumerate(open_):
            out.append(_Way(cost + _adjust(u, at, u.level + d), _swap(open_, i, u.to(at, u.level + d)), done))
        return out
    if not open_:
        return [way]
    fall = -d
    if at >= n or flowing <= MIN_STEP:  # the run's end (or the water all but stopped) closes everything still open
        return [_Way(cost + sum(shape(u, at) for u in open_) + CLOSE_MORE * (len(open_) - 1), (),
                     (*done, *((u, at) for u in open_)))]
    unheld = max(flowing + fall - sum(u.level for u in open_), 0.0)  # water flowing that no open use held: a close's
    # fall may take it with it (a flush's fading tail)
    out = []
    for i, u in enumerate(open_):  # turned down
        if u.level - fall > MIN_STEP:
            out.append(_Way(cost + _adjust(u, at, u.level - fall), _swap(open_, i, u.to(at, u.level - fall)), done))
    for size in range(1, min(3, len(open_)) + 1):  # closed, one or more
        for idx in combinations(range(len(open_)), size):
            shut = [open_[i] for i in idx]
            rest = tuple(u for i, u in enumerate(open_) if i not in idx)
            level = sum(u.level for u in shut)
            miss = fall - level
            if miss > 0:
                miss -= min(miss, unheld)
            c = cost + sum(shape(u, at) for u in shut) + CLOSE_MORE * (size - 1)
            closed = (*done, *((u, at) for u in shut))
            if not rest:
                if abs(miss) > MATCH * max(level, fall):
                    continue
                # (water left with nothing to hold it: turned down, not closed; what flowed unheld before isn't this
                # close's to answer for)
                if held >= HOLD_S and flowing - unheld >= max(MIN_STEP, KEEP_SHARE * max(u.level for u in shut)):
                    continue
                out.append(_Way(c + _miss(miss, max(level, fall)), rest, closed))
                continue
            if abs(miss) > REST_SHARE * max(level, fall):
                continue
            # the uses left open take up the miss: all of them in proportion, or (when more than one) any one
            total = sum(u.level for u in rest)
            if total - miss > MIN_STEP:
                youngest = max(rest, key=lambda u: u.start)
                out.append(_Way(c + _absorb(miss, total, youngest, at), _spread(rest, at, miss), closed))
            if len(rest) > 1:
                for j, v in enumerate(rest):
                    if v.level - miss > MIN_STEP:
                        out.append(_Way(c + _absorb(miss, v.level, v, at),
                                        _swap(rest, j, v.to(at, v.level - miss, False)), closed))
    if not out:  # (nothing fits: everything open closes here)
        out.append(_Way(cost + STUCK + sum(shape(u, at) for u in open_), (), (*done, *((u, at) for u in open_))))
    return out


def _adjust(u: _U, at: int, level: float) -> float:
    if u.swing(at, level):
        if u.turn_from > 0:  # (a turn is weighed by where it settles: the overshoot back costs only the swing)
            return ADJ_SWING + u.turn_k * (abs(math.log(level / u.turn_from)) - abs(math.log(u.level / u.turn_from)))
        return ADJ_SWING + ADJ_K * abs(math.log(level / u.level))
    if at - u.start <= ADJ_EARLY_S:  # (turned up, it weighs as any turn: a flush opened beside a just-opened use)
        return ADJ_EARLY + (ADJ_K_EARLY if level < u.level else ADJ_K) * abs(math.log(level / u.level))
    return ADJ_LATE + ADJ_K * abs(math.log(level / u.level))


def _miss(miss: float, scale: float) -> float:
    return (miss / (RES_REL * scale + RES_MIN)) ** 2 / 2


def _absorb(miss: float, level: float, u: _U, at: int) -> float:
    """Uses left open at this level taking up a close's miss: the meter's noise, or a turn that came with the close --
    up, the others' water easing back as the pressure returns; down, someone turning one down as they shut another,
    a turn like any other (u: the use it would be)."""
    base = COINCIDE if miss < 0 else ADJ_EARLY if at - u.start <= ADJ_EARLY_S else ADJ_LATE
    return min(_miss(miss, level), base + ADJ_K * abs(math.log((level - miss) / level)))


def _spread(rest: tuple[_U, ...], at: int, miss: float) -> tuple[_U, ...]:
    """The uses still open, their flows taking up a close's miss in proportion."""
    if abs(miss) < 1e-9:
        return rest
    k = (sum(u.level for u in rest) - miss) / sum(u.level for u in rest)
    return tuple(u.to(at, u.level * k, False) for u in rest)


def _swap(open_: tuple[_U, ...], i: int, u: _U) -> tuple[_U, ...]:
    return (*open_[:i], u, *open_[i + 1:])


def _mean(u: _U, end: int) -> float:
    total = 0.0
    for (a, level), (b, _) in pairwise((*u.levels, (end, 0.0))):
        total += level * (min(b, end) - a)
    return total / (end - u.start)


@dataclass(slots=True)
class _Open:
    start: int
    level: float
    levels: list[tuple[int, float]]  # (from second, level)
    adjusted: bool = False
    end: int | None = None


def _level_at(u: _Open, i: int) -> float:
    if not (u.start <= i < (u.end or 0)):
        return 0.0
    lv = 0.0
    for at, level in u.levels:
        if at <= i:
            lv = level
    return lv


def _uses(opens: list[_Open], x: list[float], y: list[float], t0: float) -> list[Use]:
    vol = [0.0] * len(opens)
    last_closed: int | None = None
    order = sorted(range(len(opens)), key=lambda k: opens[k].end or 0)
    closed_at = 0
    for i in range(len(x)):
        while closed_at < len(order) and (opens[order[closed_at]].end or 0) <= i:
            last_closed = order[closed_at]
            closed_at += 1
        levels = [_level_at(u, i) for u in opens]
        total = sum(levels)
        settled, extra = y[i] / 60.0, (x[i] - y[i]) / 60.0
        if total > 0:
            for k, lv in enumerate(levels):
                vol[k] += settled * lv / total
        else:
            extra += settled
        if extra:
            k = last_closed if last_closed is not None else max(range(len(opens)), key=lambda q: levels[q])
            vol[k] += extra
    out = []
    for k, u in enumerate(opens):
        end = u.end or len(x)
        span = [_level_at(u, i) for i in range(u.start, end)]
        others = any(o is not u and o.start < end and (o.end or 0) > u.start for o in opens)
        out.append(
            Use(
                start=t0 + u.start,
                end=t0 + end,
                flow=sum(span) / len(span),
                # Alone, its peak is the meter's; beside another use, only its own level is known.
                peak=max(span) if others else max(x[u.start:end]),
                volume=vol[k],
                overlapped=others,
                adjusted=u.adjusted,
            )
        )
    return out
