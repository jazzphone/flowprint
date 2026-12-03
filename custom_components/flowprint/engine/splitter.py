"""The splitter: a flow sensor's readings in, separate water uses out.

A run is a stretch of non-zero flow. Within a run the flow is cut into level stretches; a rise is a use starting and a
fall a use ending, and each fall closes the open use whose flow it matches, so a flush on top of a running faucet is two
uses. docs/PLAN.md, step 1, says why each part is the way it is.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise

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

# --- pairing --------------------------------------------------------------------------------------------------------
# A fall closes an open use when their flows are within this share of each other.
MATCH = 0.35
# A rise smaller than this (L/min) while a use runs is that use turned up, not another starting.
TURN_UP = 1.2
# A fall that matched an open use but leaves water flowing for HOLD_S (s) or more, with no other use open to hold it,
# turned that use down rather than off when the flow left is this much of the use's own or more (a shower from 4.0
# gal/min to 1.4: 35%).
KEEP_SHARE = 0.25
HOLD_S = 20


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

    def __init__(self) -> None:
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
        run = split(readings, t, lost=False)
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
        return split(readings, end, lost=lost)


def split(readings: list[Reading], end: float, lost: bool = False, before: Reading | None = None) -> Run:
    """One run's readings (the first non-zero to the zero that ends it, if any) as uses."""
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
        run.uses = _pair(_changes(stretches, len(y)), x, y, start)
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
    # not the flow's wobble before it).
    out: list[tuple[int, float, float]] = []  # (second, change, biggest part)
    for at, d in raw:
        if abs(d) < 1e-9:
            continue
        if out and (out[-1][1] > 0) == (d > 0) and at - out[-1][0] < RAMP_JOIN_S and at != n:
            pat, pd, big = out[-1]
            if d < 0 and abs(d) > big:
                pat, big = at, abs(d)
            out[-1] = (pat, pd + d, big)
        else:
            out.append((at, d, abs(d)))
    return [(at, d) for at, d, _ in out]


@dataclass(slots=True)
class _Open:
    start: int
    level: float
    levels: list[tuple[int, float]]  # (from second, level)
    adjusted: bool = False
    end: int | None = None


def _pair(changes: list[tuple[int, float]], x: list[float], y: list[float], t0: float) -> list[Use]:
    n = len(x)
    open_: list[_Open] = []
    done: list[_Open] = []
    flowing = 0.0  # the level after each change: the changes so far, added up
    for at, d in changes:
        flowing += d
        if d > 0:
            if at >= n:
                continue
            if open_ and d < TURN_UP:
                top = open_[-1]
                top.level += d
                top.levels.append((at, top.level))
                top.adjusted = True
            else:
                open_.append(_Open(start=at, level=d, levels=[(at, d)]))
            continue
        fall = -d
        while fall > 1e-9 and open_:
            if at >= n:  # the run's end closes everything still open
                for u in open_:
                    u.end = n
                done += open_
                open_ = []
                break
            best = min(open_, key=lambda u: abs(u.level - fall) / max(u.level, fall))
            if abs(best.level - fall) <= MATCH * max(best.level, fall):
                best.end = at
                open_.remove(best)
                done.append(best)
                fall = 0.0
            elif fall < best.level:  # smaller than any open use: the latest one turned down
                top = open_[-1]
                if fall >= top.level - MIN_STEP:  # turned down to nothing: closed
                    top.end = at
                    open_.pop()
                    done.append(top)
                    fall -= top.level
                    continue
                top.level -= fall
                top.levels.append((at, top.level))
                top.adjusted = True
                fall = 0.0
            else:  # larger than any one: the latest closes, and the rest of the fall goes on
                top = open_.pop()
                top.end = at
                done.append(top)
                fall -= top.level
        # Water still flows that no open use accounts for: the use this fall closed was turned down, not off (a shower
        # started hard and turned down by about its own flow; house, 2026-12-01: 4.0 gal/min to 1.4). Closing it left
        # nine minutes of water with no use to hold it.
        # (Not a smaller flow left: the meter's slow fade after a close, or a trickle it goes on reading after a sink
        # closes, 0.1 of its 0.65 gal/min.)
        rest = flowing - sum(u.level for u in open_)
        held = next((a for a, _ in changes if a > at), n) - at
        if (at < n and done and done[-1].end == at and held >= HOLD_S
                and rest >= max(MIN_STEP, KEEP_SHARE * done[-1].level)):
            top = done.pop()
            top.end = None
            top.level = rest
            top.levels.append((at, rest))
            top.adjusted = True
            open_.append(top)
    for u in open_:
        u.end = n
        done.append(u)
    done = [u for u in done if u.end is not None and u.end > u.start]
    if not done:
        return []
    done.sort(key=lambda u: u.start)
    return _uses(done, x, y, t0)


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
