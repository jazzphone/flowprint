"""Leaks: water that runs when it shouldn't, or longer than anything in the house runs.

Five checks, each an alert:

- **continuous**: the flow hasn't reached zero for CONTINUOUS_S (a running toilet, a hose left on, a burst pipe).
  Certain after CERTAIN_S, which is when a shut-off valve may close.
- **low_flow**: a trickle (under LOW_FLOW L/min) that hasn't stopped for LOW_FLOW_S (a dripping faucet, a slow fill).
- **too_long**: the flow has held at one level far longer than anything with that flow runs: TOO_LONG_FACTOR times
  the longest usual (95th percentile) duration of the fixtures with that flow, half again the longest use the house
  has had at that flow, and at least TOO_LONG_MIN_S. A shower at a toilet's flow isn't flagged, because the shower's
  own long runs count, kept as a fixture or not.
- **refills**: the same small use again and again with no one around: REFILLS alike uses in REFILLS_WINDOW_S, none
  with a room active or an appliance running, at fairly even gaps (a toilet flapper). Uses of a fixture a person kept
  (other than a toilet) or ignored don't count, so naming the ice maker quiets it.
- **unusual**: a big use (UNUSUAL_L, or UNUSUAL_S long) in the quiet hours or while the house is away, with no
  appliance running and not of a fixture a person kept as an appliance or irrigation.

The first three hold while their flow does and end when it stops; refills and unusual hold for HOLD_S or until
cleared.
"""

from __future__ import annotations

import datetime as dt
import math
import statistics
from dataclasses import dataclass, field
from itertools import pairwise
from zoneinfo import ZoneInfo

from .fixtures import Book, Record
from .hints import ROOMS
from .splitter import Live
from .units import GPM


@dataclass(slots=True)
class LeakSettings:
    continuous_s: float = 3600.0
    certain_s: float = 2 * 3600.0
    low_flow: float = 0.25 * GPM  # L/min
    low_flow_s: float = 1800.0
    too_long_factor: float = 3.0
    too_long_min_s: float = 900.0
    too_long_match: float = 0.25  # a fixture's flow is within this share of the flow now
    too_long_min_uses: int = 5
    too_long_longest: float = 1.5  # times the longest use at that flow
    refills: int = 4
    refills_window_s: float = 6 * 3600.0
    refills_alike: float = 1.5  # fingerprint units
    refills_even: float = 0.5  # the gaps' coefficient of variation at most
    unusual_l: float = 5 * GPM
    unusual_s: float = 600.0
    quiet_from: int = 0  # local hour
    quiet_to: int = 5
    hold_s: float = 12 * 3600.0
    timezone: str = "UTC"


KINDS = ("continuous", "low_flow", "too_long", "refills", "unusual")


@dataclass(slots=True)
class Alert:
    kind: str
    since: float
    text: str
    fixture: str | None = None
    uses: list[str] = field(default_factory=list)
    certain: bool = False
    until: float | None = None  # refills and unusual end on their own then


class LeakWatch:
    """The leak checks. Call live() every so often while water runs, and use() with each use as it is kept."""

    def __init__(self, book: Book, settings: LeakSettings | None = None) -> None:
        self.book = book
        self.settings = settings or LeakSettings()
        self.active: dict[str, Alert] = {}
        self._tz = ZoneInfo(self.settings.timezone)
        self._typical: list[tuple[float, float]] | None = None  # (flow, usual long duration) per fixture
        self._longest: list[tuple[float, float]] | None = None  # (flow, duration) of every use, longest first

    # --- while water runs ---

    def live(self, now: float, run: Live | None) -> list[Alert]:
        """The flow checks: a run still open (or None when the water is off). Returns the alerts that began."""
        s = self.settings
        began: list[Alert] = []
        if run is None:
            for kind in ("continuous", "low_flow", "too_long"):
                self.active.pop(kind, None)
            self._expire(now)
            return began
        open_for = now - run.start
        if open_for >= s.continuous_s:
            alert = self.active.get("continuous")
            if alert is None:
                alert = self._begin("continuous", run.start, f"Water has run without stopping for {_span(open_for)}")
                began.append(alert)
            alert.text = f"Water has run without stopping for {_span(open_for)}"
            alert.certain = open_for >= s.certain_s
        if run.level < s.low_flow and now - run.level_since >= s.low_flow_s and "low_flow" not in self.active:
            gpm = run.level / GPM
            began.append(self._begin("low_flow", run.level_since,
                                     f"A trickle ({gpm:.2f} gal/min) has run for {_span(now - run.level_since)}"))
        if run.level >= s.low_flow:
            self.active.pop("low_flow", None)
        limit = self._too_long_limit(run.level)
        held = now - run.level_since
        if limit is not None and held >= limit:
            if "too_long" not in self.active:
                began.append(self._begin("too_long", run.level_since,
                                         f"{run.level / GPM:.1f} gal/min has run for {_span(held)}, "
                                         f"longer than anything in the house runs at that flow"))
        else:
            self.active.pop("too_long", None)
        self._expire(now)
        return began

    # --- each use ---

    def use(self, rec: Record, away: bool = False) -> list[Alert]:
        """The use checks, for a use just kept in the book. Returns the alerts that began."""
        self._typical = self._longest = None
        began: list[Alert] = []
        if (a := self._refills(rec)) is not None:
            began.append(a)
        if (a := self._unusual(rec, away)) is not None:
            began.append(a)
        self._expire(rec.end)
        return began

    def clear(self, kind: str) -> None:
        self.active.pop(kind, None)

    # --- inside ---

    def _begin(self, kind: str, since: float, text: str, **kw) -> Alert:
        alert = Alert(kind=kind, since=since, text=text, **kw)
        self.active[kind] = alert
        return alert

    def _expire(self, now: float) -> None:
        for kind in [k for k, a in self.active.items() if a.until is not None and a.until <= now]:
            del self.active[kind]

    def _too_long_limit(self, level: float) -> float | None:
        s = self.settings
        if self._typical is None:
            self._typical = []
            for f in self.book.fixtures.values():
                rs = self.book.uses_of(f.id)
                if len(rs) >= s.too_long_min_uses:
                    durations = sorted(r.duration for r in rs)
                    self._typical.append((statistics.median(r.flow for r in rs),
                                          durations[min(len(durations) - 1, int(0.95 * len(durations)))]))
        if self._longest is None:
            self._longest = sorted(((r.flow, r.duration) for r in self.book.records), key=lambda fd: -fd[1])

        def near(flow: float) -> bool:
            return abs(flow - level) <= s.too_long_match * max(flow, level)

        usual = [d for flow, d in self._typical if near(flow)]
        longest = next((d for flow, d in self._longest if near(flow)), None)
        if not usual and longest is None:
            return None
        return max(s.too_long_min_s, s.too_long_factor * max(usual, default=0.0),
                   s.too_long_longest * (longest or 0.0))

    def _excused(self, rec: Record) -> bool:
        """A use of a fixture a person kept as something other than a toilet, or ignored."""
        fx = self.book.fixtures.get(rec.fixture) if rec.fixture else None
        return fx is not None and (fx.ignored or (fx.confirmed and fx.kind != "toilet"))

    @staticmethod
    def _unattended(rec: Record) -> bool:
        """No room active, no flush just before and no appliance running when it started."""
        return not rec.context.get(ROOMS) and not rec.context.get("after") and not any(
            v == "on" for k, v in rec.context.items() if k not in ("room", ROOMS)
        )

    def _refills(self, rec: Record) -> Alert | None:
        s = self.settings
        if not self._unattended(rec) or self._excused(rec) or "refills" in self.active:
            return None
        p = rec.point
        alike = [
            r for r in self.book.records
            if rec.start - s.refills_window_s <= r.start <= rec.start and self._unattended(r) and not self._excused(r)
            and math.dist(r.point, p) <= s.refills_alike
        ]
        if len(alike) < s.refills:
            return None
        alike.sort(key=lambda r: r.start)
        gaps = [b.start - a.start for a, b in pairwise(alike)]
        mean = statistics.mean(gaps)
        if mean <= 0 or statistics.pstdev(gaps) / mean > s.refills_even:
            return None
        fx = self.book.fixtures.get(rec.fixture) if rec.fixture else None
        what = f"{fx.name} " if fx else ""
        return self._begin(
            "refills", alike[0].start,
            f"The same {rec.volume / GPM:.2f} gal {what}use {len(alike)} times about every {_span(mean)}, "
            f"with no one around: a toilet leaking into its bowl? (Name it if it's an ice maker or a softener.)",
            fixture=rec.fixture, uses=[r.id for r in alike], until=rec.end + s.hold_s,
        )

    def _unusual(self, rec: Record, away: bool) -> Alert | None:
        s = self.settings
        if rec.volume < s.unusual_l and rec.duration < s.unusual_s:
            return None
        if any(v == "on" for k, v in rec.context.items() if k not in ("room", ROOMS)):
            return None
        fx = self.book.fixtures.get(rec.fixture) if rec.fixture else None
        if fx is not None and fx.confirmed and fx.kind in ("appliance", "irrigation"):
            return None
        hour = dt.datetime.fromtimestamp(rec.start, self._tz).hour
        quiet = (s.quiet_from <= hour < s.quiet_to) if s.quiet_from <= s.quiet_to else (
            hour >= s.quiet_from or hour < s.quiet_to)
        if not (quiet or away):
            return None
        when = "while the house is away" if away else "in the quiet hours"
        what = f" ({fx.name})" if fx else ""
        return self._begin(
            "unusual", rec.start,
            f"{rec.volume / GPM:.1f} gal over {_span(rec.duration)}{what} {when}",
            fixture=rec.fixture, uses=[rec.id], until=rec.end + s.hold_s,
        )


def _span(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"
