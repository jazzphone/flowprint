"""Fixtures: uses that look alike, grouped, named and corrected by the person who lives with them.

Each use has a fingerprint: its flow and its duration, on log scales so that 10% more flow is the same step for a faucet
as for a shower. Uses whose fingerprints crowd together are a candidate fixture (mean shift finds the crowds). A new use
joins the nearest fixture it fits, or waits unsorted until the next regroup. What a person says is kept: a named fixture
is confirmed and stays; a merged fixture keeps each part it was made of; a use moved by hand stays where it was put.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field

from .splitter import Use
from .units import GPM

# --- fingerprints ---------------------------------------------------------------------------------------------------
# One unit of fingerprint distance is this much on a log scale: about 10% of flow, about 25% of duration.
FLOW_UNIT = 0.10
DURATION_UNIT = 0.25
# A part's spread is never tighter than this (units), so a tight crowd still takes a use a little off its center.
MIN_SPREAD = 0.6
# A use joins a fixture's part when it is within this many spreads of its center.
JOIN = 2.5

# --- grouping -------------------------------------------------------------------------------------------------------
CELL = 0.5  # units; uses are counted in cells this size before the crowds are found
BANDWIDTH = 1.0  # units
MODES_MERGE = 0.6  # units; crowds whose centers are this close are one
MIN_USES = 6  # a crowd this big is a candidate fixture
SAME_CANDIDATE = 1.0  # units; a regrouped candidate this close to an old one is the old one, name and all

KINDS = ("toilet", "shower", "bath", "faucet", "appliance", "irrigation", "small", "other")
KIND_NAMES = {
    "toilet": "Toilet",
    "shower": "Shower",
    "bath": "Bath",
    "faucet": "Faucet",
    "appliance": "Appliance",
    "irrigation": "Irrigation",
    "small": "Small Use",
    "other": "Fixture",
}


def fingerprint(flow: float, duration: float) -> tuple[float, float]:
    """A use's place on the fixtures' map (flow L/min, duration s)."""
    return (math.log(max(flow, 0.01)) / FLOW_UNIT, math.log(max(duration, 1.0)) / DURATION_UNIT)


def flow_and_duration(point: tuple[float, float]) -> tuple[float, float]:
    return (math.exp(point[0] * FLOW_UNIT), math.exp(point[1] * DURATION_UNIT))


def guess_kind(flow: float, duration: float) -> str:
    """What a fixture with this typical flow (L/min) and duration (s) most likely is. Only a starting name."""
    gpm = flow / GPM
    if gpm < 0.15:
        return "small"
    if duration >= 1200 and gpm >= 1.0:
        return "irrigation"
    if duration >= 180:
        if gpm > 3.0:
            return "bath"
        if gpm >= 1.0:
            return "shower"
    if 1.8 <= gpm <= 4.5 and 15 <= duration <= 75:
        return "toilet"
    if gpm < 1.8 and duration < 300:
        return "faucet"
    return "other"


# --- what is kept ---------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Record:
    """A use as the book keeps it."""

    id: str
    start: float
    end: float
    flow: float
    peak: float
    volume: float
    small: bool = False
    overlapped: bool = False
    adjusted: bool = False
    fixture: str | None = None
    pinned: bool = False  # put where it is by a person; regrouping never moves it
    context: dict[str, str] = field(default_factory=dict)  # hint sensors' states when it started

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def point(self) -> tuple[float, float]:
        return fingerprint(self.flow, self.duration)


@dataclass(slots=True)
class Part:
    """One crowd of a fixture: a center and a spread on the fingerprint map."""

    center: tuple[float, float]
    spread: tuple[float, float] = (MIN_SPREAD, MIN_SPREAD)

    def distance(self, p: tuple[float, float]) -> float:
        return math.hypot((p[0] - self.center[0]) / self.spread[0], (p[1] - self.center[1]) / self.spread[1])


@dataclass(slots=True)
class Fixture:
    id: str
    name: str
    kind: str
    parts: list[Part]
    confirmed: bool = False  # a person named or kept it
    ignored: bool = False  # a person said it is not a fixture; its uses stay with it, out of the way

    def distance(self, p: tuple[float, float]) -> float:
        return min(part.distance(p) for part in self.parts)

    def nearest_part(self, p: tuple[float, float]) -> int:
        return min(range(len(self.parts)), key=lambda i: self.parts[i].distance(p))


class FixtureError(ValueError):
    """A correction that cannot be made, and why."""


# --- the book -------------------------------------------------------------------------------------------------------


class Book:
    """Every use kept, and the fixtures they make."""

    VERSION = 1

    def __init__(self, keep_days: float = 90.0) -> None:
        self.keep_days = keep_days
        self.fixtures: dict[str, Fixture] = {}
        self.records: list[Record] = []
        self._ids: set[str] = set()
        self._next_fixture = 1

    # --- uses in ---

    def add(self, use: Use, context: dict[str, str] | None = None) -> Record:
        """Keep a new use, joined to the fixture it fits (or unsorted)."""
        rid = self._record_id(use.start)
        rec = Record(
            id=rid,
            start=use.start,
            end=use.end,
            flow=use.flow,
            peak=use.peak,
            volume=use.volume,
            small=use.small,
            overlapped=use.overlapped,
            adjusted=use.adjusted,
            context=dict(context or {}),
        )
        rec.fixture = self._fits(rec.point, self.fixtures.values())
        self.records.append(rec)
        return rec

    def prune(self, now: float) -> int:
        """Forget uses older than keep_days; a fixture with none left stays (if confirmed) or goes."""
        cut = now - self.keep_days * 86400
        before = len(self.records)
        self.records = [r for r in self.records if r.start >= cut]
        self._ids = {r.id for r in self.records}
        held = {r.fixture for r in self.records}
        for fid in [f.id for f in self.fixtures.values() if not f.confirmed and f.id not in held]:
            del self.fixtures[fid]
        return before - len(self.records)

    # --- regrouping ---

    def regroup(self) -> None:
        """Group the uses again: confirmed fixtures keep theirs, the rest crowd into candidates."""
        kept = [f for f in self.fixtures.values() if f.confirmed or f.ignored]
        self._refit(kept)
        pool: list[Record] = []
        for r in self.records:
            if r.pinned:
                continue
            r.fixture = self._fits(r.point, kept)
            if r.fixture is None:
                pool.append(r)
        old = [f for f in self.fixtures.values() if not (f.confirmed or f.ignored)]
        for f in old:
            del self.fixtures[f.id]
        groups = [g for g in crowds([r.point for r in pool]) if len(g) >= MIN_USES]
        groups.sort(key=len, reverse=True)
        for g in groups:
            members = [pool[i] for i in g]
            part = _fit_part([m.point for m in members])
            reused = next((f for f in old if math.dist(f.parts[0].center, part.center) <= SAME_CANDIDATE), None)
            if reused:
                old.remove(reused)
                fx = Fixture(id=reused.id, name=reused.name, kind=reused.kind, parts=[part])
            else:
                flow, duration = flow_and_duration(part.center)
                kind = guess_kind(flow, duration)
                fx = Fixture(id=self._fixture_id(), name=self._free_name(kind), kind=kind, parts=[part])
            self.fixtures[fx.id] = fx
            for m in members:
                m.fixture = fx.id

    # --- corrections ---

    def rename(self, fid: str, name: str) -> Fixture:
        """Name a fixture, which keeps it."""
        fx = self._get(fid)
        name = name.strip()
        if not name:
            raise FixtureError("a fixture's name can't be empty")
        if any(f.name.casefold() == name.casefold() for f in self.fixtures.values() if f.id != fid):
            raise FixtureError(f"another fixture is already named {name}")
        fx.name, fx.confirmed = name, True
        return fx

    def set_kind(self, fid: str, kind: str) -> Fixture:
        if kind not in KINDS:
            raise FixtureError(f"kind must be one of {', '.join(KINDS)}")
        fx = self._get(fid)
        fx.kind = kind
        return fx

    def confirm(self, fid: str) -> Fixture:
        fx = self._get(fid)
        fx.confirmed = True
        return fx

    def ignore(self, fid: str, ignored: bool = True) -> Fixture:
        fx = self._get(fid)
        fx.ignored = ignored
        return fx

    def merge(self, into: str, other: str) -> Fixture:
        """Two fixtures are one: other's uses and parts go to into, which is kept."""
        if into == other:
            raise FixtureError("a fixture can't be merged with itself")
        keep, gone = self._get(into), self._get(other)
        keep.parts += gone.parts
        keep.confirmed = True
        for r in self.records:
            if r.fixture == other:
                r.fixture = into
        del self.fixtures[other]
        self._refit([keep])
        return keep

    def split(self, fid: str) -> list[Fixture]:
        """One fixture is really several: its parts come apart, or its uses are grouped again more finely."""
        fx = self._get(fid)
        members = [r for r in self.records if r.fixture == fid]
        if len(fx.parts) > 1:
            groups: list[list[Record]] = [[] for _ in fx.parts]
            for r in members:
                groups[fx.nearest_part(r.point)].append(r)
            parts = list(fx.parts)
        else:
            idx = [g for g in crowds([r.point for r in members], bandwidth=BANDWIDTH / 2) if len(g) >= MIN_USES // 2]
            if len(idx) < 2:
                raise FixtureError(f"{fx.name}'s uses look alike: there is nothing to split")
            idx.sort(key=len, reverse=True)
            groups = [[members[i] for i in g] for g in idx]
            parts = [_fit_part([r.point for r in g]) for g in groups]
            grouped = {r.id for g in groups for r in g}
            for r in members:  # a use in no group goes with the part it is nearest
                if r.id not in grouped:
                    k = min(range(len(parts)), key=lambda i: parts[i].distance(r.point))
                    groups[k].append(r)
        out = []
        for k, (part, group) in enumerate(zip(parts, groups, strict=True)):
            if k == 0:
                fx.parts = [part]
                target = fx
            else:
                flow, duration = flow_and_duration(part.center)
                kind = guess_kind(flow, duration)
                target = Fixture(id=self._fixture_id(), name=self._free_name(kind), kind=kind, parts=[part])
                self.fixtures[target.id] = target
            for r in group:
                r.fixture = target.id
            out.append(target)
        self._refit(out)
        return out

    def relabel(self, rid: str, fid: str | None) -> Record:
        """Put one use with a fixture (or with none: it was no fixture's), and keep it there."""
        rec = next((r for r in self.records if r.id == rid), None)
        if rec is None:
            raise FixtureError(f"no use {rid}")
        if fid is not None:
            self._get(fid)
        rec.fixture, rec.pinned = fid, True
        return rec

    # --- reading ---

    def uses_of(self, fid: str | None, since: float = 0.0) -> list[Record]:
        return [r for r in self.records if r.fixture == fid and r.start >= since]

    def unsorted(self, since: float = 0.0) -> list[Record]:
        return self.uses_of(None, since)

    # --- storing ---

    def to_dict(self) -> dict:
        return {
            "version": self.VERSION,
            "next_fixture": self._next_fixture,
            "fixtures": [asdict(f) for f in self.fixtures.values()],
            "records": [asdict(r) for r in self.records],
        }

    @classmethod
    def from_dict(cls, data: dict, keep_days: float = 90.0) -> Book:
        book = cls(keep_days)
        book._next_fixture = int(data.get("next_fixture", 1))
        for f in data.get("fixtures", []):
            parts = [Part(tuple(p["center"]), tuple(p["spread"])) for p in f["parts"]]
            book.fixtures[f["id"]] = Fixture(
                id=f["id"], name=f["name"], kind=f["kind"], parts=parts,
                confirmed=f.get("confirmed", False), ignored=f.get("ignored", False),
            )
        for r in data.get("records", []):
            book.records.append(Record(**r))
        book._ids = {r.id for r in book.records}
        return book

    # --- inside ---

    def _get(self, fid: str) -> Fixture:
        fx = self.fixtures.get(fid)
        if fx is None:
            raise FixtureError(f"no fixture {fid}")
        return fx

    def _fits(self, p: tuple[float, float], fixtures) -> str | None:
        best, bd = None, JOIN
        for f in fixtures:
            d = f.distance(p)
            if d <= bd:
                best, bd = f.id, d
        return best

    def _refit(self, fixtures: list[Fixture]) -> None:
        """Each part's center and spread again, from the uses nearest it."""
        for fx in fixtures:
            by_part: dict[int, list[tuple[float, float]]] = defaultdict(list)
            for r in self.records:
                if r.fixture == fx.id:
                    by_part[fx.nearest_part(r.point)].append(r.point)
            for i, pts in by_part.items():
                if len(pts) >= 3:
                    fx.parts[i] = _fit_part(pts)

    def _record_id(self, start: float) -> str:
        base = f"u{int(start)}"
        rid, n = base, 1
        while rid in self._ids:
            n += 1
            rid = f"{base}-{n}"
        self._ids.add(rid)
        return rid

    def _fixture_id(self) -> str:
        fid = f"f{self._next_fixture}"
        self._next_fixture += 1
        return fid

    def _free_name(self, kind: str) -> str:
        names = {f.name for f in self.fixtures.values()}
        base = KIND_NAMES[kind]
        n = 1
        while f"{base} {n}" in names:
            n += 1
        return f"{base} {n}"


def _fit_part(points: list[tuple[float, float]]) -> Part:
    """A crowd's center (its median) and spread (a robust standard deviation, never under MIN_SPREAD)."""
    center = (_median([p[0] for p in points]), _median([p[1] for p in points]))
    spread = tuple(
        max(MIN_SPREAD, 1.4826 * _median([abs(p[d] - center[d]) for p in points])) for d in (0, 1)
    )
    return Part(center, spread)  # type: ignore[arg-type]


def _median(v: list[float]) -> float:
    s = sorted(v)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def crowds(points: list[tuple[float, float]], bandwidth: float = BANDWIDTH) -> list[list[int]]:
    """Groups of points that crowd around one center (mean shift over cells), as lists of the points' indexes."""
    if not points:
        return []
    cell = CELL * bandwidth / BANDWIDTH
    cells: Counter = Counter()
    of: list[tuple[int, int]] = []
    for p in points:
        c = (round(p[0] / cell), round(p[1] / cell))
        cells[c] += 1
        of.append(c)
    weighted = [((i * cell, j * cell), w) for (i, j), w in cells.items()]
    reach = (3 * bandwidth) ** 2
    modes: list[tuple[float, float]] = []
    mode_of: dict[tuple[int, int], int] = {}
    for c in sorted(cells):
        p = (c[0] * cell, c[1] * cell)
        for _ in range(100):
            sx = sy = sw = 0.0
            for (x, y), w in weighted:
                d2 = (x - p[0]) ** 2 + (y - p[1]) ** 2
                if d2 < reach:
                    k = w * math.exp(-d2 / (2 * bandwidth * bandwidth))
                    sx, sy, sw = sx + k * x, sy + k * y, sw + k
            q = (sx / sw, sy / sw)
            if abs(q[0] - p[0]) + abs(q[1] - p[1]) < 1e-3:
                p = q
                break
            p = q
        for k, m in enumerate(modes):
            if math.dist(m, p) < MODES_MERGE * bandwidth / BANDWIDTH:
                mode_of[c] = k
                break
        else:
            modes.append(p)
            mode_of[c] = len(modes) - 1
    groups: list[list[int]] = [[] for _ in modes]
    for i, c in enumerate(of):
        groups[mode_of[c]].append(i)
    return [g for g in groups if g]
