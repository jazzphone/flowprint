"""Fixtures: uses that look alike, grouped, named and corrected by the person who lives with them.

Each use has a fingerprint: its flow and its duration, on log scales so that 10% more flow is the same step for a faucet
as for a shower. Uses whose fingerprints crowd together are a candidate fixture (mean shift finds the crowds). A new use
joins the nearest fixture it fits, or waits unsorted until the next regroup. What a person says is kept: a named fixture
is confirmed and stays; a merged fixture keeps each part it was made of; a use moved by hand stays where it was put.
"""

from __future__ import annotations

import bisect
import math
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field

from .hints import (
    AFTER,
    DAY,
    FANS,
    FILL,
    FILL_LPM,
    HOT_RATE,
    HUMID,
    OWN_KEYS,
    PEOPLE,
    REFILL,
    ROOM,
    ROOMS,
    SPOTS,
    SPOTS_EMPTY,
    TANK_BUSY_L,
    TANK_BUSY_S,
    WHEN,
    Hints,
)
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
# (0.2.36) ...or, for the use's own room's fixture, this many, when the look-alikes it fits are of rooms no one was in:
# a faucet of many tight parts has gaps a use of its falls in (on one house the primary bathroom's sink uses, 2.6-3.6
# out, went to a kid's bathroom faucet nobody was in).
ROOM_JOIN = 4.0

# --- grouping -------------------------------------------------------------------------------------------------------
CELL = 0.5  # units; uses are counted in cells this size before the crowds are found
BANDWIDTH = 1.0  # units
MODES_MERGE = 0.6  # units; crowds whose centers are this close are one
MIN_USES = 6  # a crowd this big is a candidate fixture
SAME_CANDIDATE = 1.0  # units; a regrouped candidate this close to an old one is the old one, name and all

# --- hints ----------------------------------------------------------------------------------------------------------
# A use that starts while a kept toilet refills, or within AFTER_FLUSH_S after, is credited to that toilet's room:
# hands are washed after a flush, at that bathroom's sink. That's surer than any motion sensor.
AFTER_FLUSH_S = 180.0
# Likewise a short use (a sink's) within AFTER_SHOWER_S after a kept shower or bath ends, when that bathroom shows
# activity (or no room does): someone drying off and at the sink. On one house (2026-11-29), of 24 such uses within 10
# minutes, 20 had the shower's own bathroom active; the other 4 only the kitchen, and those are left to the hints.
AFTER_SHOWER_S = 600.0
AFTER_SHOWER_MAX_S = 180.0  # a use this long or shorter
# (Not a use put with an appliance: a washer's fill just after a flush is no hand-wash. On one house, 21 of 66 short
# uses after a flush were the washer's. Whether an appliance was running says too little: a washer-dryer's circuit was
# on during 63% of that house's uses.)
# A use as long as a shower whose humidity rose in one room only is credited to that room: humidity rises for a shower
# there and nowhere else.
SHOWER_MIN_S = 180.0
# (0.2.34) Such a use is that room's kept shower or bath when it is within this many spreads of one's shape, though
# outside JOIN: a shower is run hotter, longer or lower some days, and a busy faucet's looser shape elsewhere would
# otherwise take it. On one house, 3 of a daughter's showers (14-24 minutes, at 0.9-1.7 gal/min, humidity rising only
# in her bathroom) were 3.2-4.0 spreads from her shower and went to another bathroom's faucet, or to none.
HUMID_JOIN = 5.0
# (0.2.41) A tub filling runs at its spout's one rate: a use whose peak ran this far above its mean flow, that its
# room's kept shower fits too, is the shower's, not the bath's. On one house a shower started at the tub spout (3.3
# gal/min) for two minutes, then ran at the head's 2.3: its mean, 3.1, fit the bath better than the shower. The house's
# tub fills ran at 1.01. A tub used on and off (a dog washed in it) is unsteady too, but no shower fits it: still the bath.
BATH_STEADY = 1.1
# Otherwise a use is credited to one of the rooms active when it started: of those more typical of its fixture than of the
# house's uses (lift of 1 or more), the hints' room when it's one, else the most typical.
# A fixture's uses come from several rooms when at least two each hold this share (and MIN_ROOM_USES): split by room.
ROOM_SPLIT_SHARE = 0.12
MIN_ROOM_USES = 5
# A fixture is in a room when this share of its uses come from it.
ROOM_SHARE = 0.6
# A fixture is an appliance's when this share of its uses start while it runs, and that is this many standard
# deviations more than the house's uses would give by chance (a binomial z-score). A machine that runs for hours
# (a washer-dryer) is on during many of the house's uses, so how often alone says little.
APPLIANCE_SHARE = 0.6
APPLIANCE_Z = 4.0
# TEACHING A NEW FIXTURE (0.2.16): when the lesson's use fits a group Flowprint found but nobody named, and most of that
# group's uses (this share or more) are in the new fixture's room, the group is the fixture: it takes the name, and its
# uses come with it, rather than a second fixture beside it. A kept fixture of that room the use fits as well is a
# look-alike: the person says whether the two are one.
ADOPT_ROOM_SHARE = 0.5
# (0.2.17) An appliance that counts its own water: a use its meter claimed is its, whatever its shape (on one house the
# washer-dryer's rinse fills, 2.5 gal/min for 2 minutes, had gone to the kitchen faucet: 25 of its 33 gallons one day).
# Its meter is the kept appliance most of whose claimed uses it holds, once it holds this many.
METER_MIN_USES = 3
# (0.2.27) A faucet runs no faster than this: US law caps faucets at 2.2 gal/min (at 60 psi; bathroom ones are often
# 1.5), and a tenth over for the meter. A use faster is a toilet's, a tub's, a machine's -- never a faucet's. On one
# house, faucets had taken on the shape of flushes and fills (a bedroom bathroom's sink, with no toilet, had 24 uses at
# a flush's 2.5-3 gal/min), and kept taking them.
FAUCET_MAX_LPM = 2.2 * 1.1 * GPM
# VERIFY (0.2.20): the uses to ask a person about first are those Flowprint is least sure of -- another kept fixture
# scores within VERIFY_GAP of the one it chose (log-odds: about 7 to 1) -- least sure first, from the last VERIFY_DAYS.
# Each answer pins the use where it belongs, and the fixtures' shapes and habits learn from it (active learning: the
# answers that teach the most are asked for first).
VERIFY_GAP = 2.0
VERIFY_DAYS = 14

KINDS = ("toilet", "shower", "bath", "faucet", "appliance", "irrigation", "small", "other")

# --- what's in each room (0.2.8) ------------------------------------------------------------------------------------
# A person says what each room has: toilets, showers, baths, sinks (faucets) and water appliances. A fixture of a kind
# is only ever credited to, named for or split into a room that has one. A room not said falls back to its name: a
# toilet, a shower or a bath only in a room named a bathroom (or with one already kept), anything else anywhere.
INVENTORY_KINDS = ("toilet", "shower", "bath", "faucet", "appliance")
# (0.2.16) A room's other water fixtures, by name: a fridge's dispenser, an ice maker, a pot filler ({"others": [...]}).
# Each is "not found yet" until a kept fixture has its name ("Kitchen Fridge Dispenser"). Its kind, from its name:
OTHERS = "others"
OTHER_KIND_WORDS = (("faucet", ("sink", "faucet", "filler", "tap")), ("toilet", ("toilet", "bidet")),
                    ("shower", ("shower",)), ("bath", ("tub", "bath")), ("irrigation", ("hose", "spigot", "sprinkler")))
BATHROOM_WORDS = ("bath", "toilet", "powder", "restroom", "lavatory", "shower", "wc")
BATHROOM_KINDS = ("toilet", "shower", "bath")
TOP_UPS = "Top-ups"  # the candidate a leak's top-ups (REFILL) make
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


def other_kind(name: str) -> str:
    """The kind of a room's other fixture, from its name: a pot filler is a faucet; a dispenser or ice maker small."""
    low = name.casefold()
    return next((kind for kind, words in OTHER_KIND_WORDS if any(w in low for w in words)), "small")


def other_names(text: str | list[str] | None) -> list[str]:
    """A room's other fixtures as a person typed them ("Fridge Dispenser, ice maker"): each once, in title case."""
    items = text.split(",") if isinstance(text, str) else list(text or [])
    out: list[str] = []
    for item in items:
        name = " ".join(w[:1].upper() + w[1:] for w in str(item).split())
        if name and name.casefold() not in {o.casefold() for o in out}:
            out.append(name)
    return out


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


@dataclass(slots=True)
class Suggestion:
    """Something the hints say about a fixture, for a person to accept or not."""

    action: str  # "split_by_room", "name", "appliance"
    text: str
    share: float
    name: str | None = None  # the name it suggests
    room: str | None = None
    entity_id: str | None = None


# --- the book -------------------------------------------------------------------------------------------------------


class Book:
    """Every use kept, and the fixtures they make."""

    VERSION = 1

    def __init__(self, keep_days: float = 90.0) -> None:
        self.keep_days = keep_days
        self.fixtures: dict[str, Fixture] = {}
        self.records: list[Record] = []
        # what each room has, as a person said it ({room: {kind: count}}): the house's, set from its options, not stored
        self.inventory: dict[str, dict] = {}
        # the meters of appliances that count their own water (their context keys: a use one claimed says "on"); the
        # house's, set from its hints, not stored
        self.meters: set[str] = set()
        # (0.2.37) the rooms whose humidity Flowprint reads: there a shower says where it ran by its air (`not_claimable`);
        # the house's, set from its hints, not stored
        self.humid_rooms: set[str] = set()
        # (0.2.18) each spot's fixture ({"Kitchen Sink": "f2"}): a use no one was at the spot for isn't that fixture's,
        # when it fits another; the house's, set from its options, not stored
        self.spot_fixtures: dict[str, str] = {}
        # (0.2.25) each appliance hint's name ({entity id: "Dishwasher"}): the kept appliance of that name is the one it
        # says runs; the house's, set from its hints, not stored
        self.appliances: dict[str, str] = {}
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
        fixtures = list(self.fixtures.values())
        rec.fixture = self._place(rec, fixtures, self._profiles(fixtures))
        self._mark_after_flush([rec])
        self.records.append(rec)
        return rec

    def _toilet_rooms(self, kinds: tuple[str, ...] = ("toilet",)) -> dict[str, str]:
        """Each kept fixture of these kinds and its room, from its name ("Hall Bath Toilet": Hall Bath)."""
        out = {}
        for f in self.fixtures.values():
            if f.confirmed and not f.ignored and f.kind in kinds:
                base = KIND_NAMES[f.kind]
                if f.name.endswith(f" {base}"):
                    out[f.id] = f.name[: -len(base) - 1]
        return out

    def _mark_after_flush(self, records: list[Record]) -> None:
        """Mark each use that starts during or just after a kept toilet's flush with that toilet's room; else a short
        one just after a kept shower or bath, when that bathroom shows activity or no room does."""
        rooms = self._toilet_rooms()
        flushes = sorted((r.start, r.end, rooms[r.fixture]) for r in self.records if r.fixture in rooms)
        ends = [e for _, e, _ in flushes]
        washes = self._toilet_rooms(("shower", "bath"))
        showers = sorted((r.end, washes[r.fixture]) for r in self.records if r.fixture in washes)
        shower_ends = [e for e, _ in showers]
        for rec in records:
            rec.context.pop(AFTER, None)
            fx = self.fixtures.get(rec.fixture) if rec.fixture else None
            if rec.fixture in rooms or rec.fixture in washes or (fx is not None and fx.kind == "appliance"):
                continue
            i = bisect.bisect_left(ends, rec.start - AFTER_FLUSH_S)
            for start, _, room in flushes[i:]:
                if start >= rec.start:
                    break
                rec.context[AFTER] = room
            if AFTER in rec.context or rec.duration > AFTER_SHOWER_MAX_S:
                continue
            j = bisect.bisect_left(shower_ends, rec.start - AFTER_SHOWER_S)
            near = [room for end, room in showers[j:] if end < rec.start]
            if near:
                room, active = near[-1], _active(rec)
                if room in active or not active:
                    rec.context[AFTER] = room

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
        self._memo: dict | None = {}  # (what every use's placing asks alike, worked out once: _meter_fix, _fill_active)
        try:
            self._regroup()
        finally:
            self._memo = None

    def _regroup(self) -> None:
        kept = [f for f in self.fixtures.values() if f.confirmed or f.ignored]
        self._mark_after_flush(self.records)
        self._prune_parts(kept)
        self._refit(kept)
        profiles = self._profiles(kept)
        pool: list[Record] = []
        refills: list[Record] = []
        for r in self.records:
            if r.pinned:
                continue
            r.fixture = self._place(r, kept, profiles)
            if r.fixture is None:
                (refills if r.context.get(REFILL) else pool).append(r)
        old = [f for f in self.fixtures.values() if not (f.confirmed or f.ignored)]
        for f in old:
            del self.fixtures[f.id]
        # (a leak's top-ups never join a faucet's candidate: they are one of their own, TOP_UPS, for the person to keep
        # as Small use if it's an ice maker the alert caught)
        if len(refills) >= MIN_USES:
            was = next((f for f in old if f.name == TOP_UPS), None)
            if was:
                old.remove(was)
            fx = Fixture(id=was.id if was else self._fixture_id(), name=was.name if was else self._free_name_like(TOP_UPS),
                         kind="small", parts=[_fit_part([r.point for r in refills])])
            self.fixtures[fx.id] = fx
            for r in refills:
                r.fixture = fx.id
        groups = [[pool[i] for i in g] for g in crowds([r.point for r in pool]) if len(g) >= MIN_USES]
        groups.sort(key=len, reverse=True)
        for members in groups:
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
            target.confirmed = True  # a person split it: each part is kept
            for r in group:
                r.fixture = target.id
            out.append(target)
        self._refit(out)
        return out

    def split_by_room(self, fid: str, into: dict[str, str] | None = None) -> list[Fixture]:
        """One fixture per room its uses come from (two identical toilets): the same shape, told apart by the room.

        Each room holding ROOM_SPLIT_SHARE of the uses gets a fixture named for it, or, for a room in `into`, joins
        that kept fixture (more of "Master Bathroom Faucet"). Uses from no room, or a room with too few, stay with
        the first new one (or, when every room joined another, with this candidate). Afterward a new use goes to the
        look-alike its room matches.
        """
        fx = self._get(fid)
        into = into or {}
        members = [r for r in self.records if r.fixture == fid]
        credited = self._credited_rooms(members)
        rooms = _shares(credited, len(members))
        big = [room for room, (n, share) in rooms.items() if share >= ROOM_SPLIT_SHARE and n >= MIN_ROOM_USES]
        if len(big) < 2:
            raise FixtureError(f"{fx.name}'s uses don't come from two rooms")
        big.sort(key=lambda room: -rooms[room][0])
        base = KIND_NAMES.get(fx.kind, "Fixture")
        out = []
        own_used = False
        for room in big:
            if room in into and into[room] in self.fixtures:
                target = self.fixtures[into[room]]
                target.parts += [Part(p.center, p.spread) for p in fx.parts]  # its shape joins, as in a merge
            elif not own_used:
                target, own_used = fx, True
            else:
                target = Fixture(
                    id=self._fixture_id(), name="", kind=fx.kind,
                    parts=[Part(p.center, p.spread) for p in fx.parts],
                )
                self.fixtures[target.id] = target
            if room not in into:
                target.name = self._free_name_like(f"{room} {base}", target.id)
            target.confirmed = True
            for r in members:
                if credited.get(r.id) == room:
                    r.fixture = target.id
            out.append(target)
        return out

    def suggestions(self, fid: str, hints: Hints | None = None) -> list[Suggestion]:
        """What the hints say about a fixture: it is in one room, its uses come from several, or it is an appliance's."""
        fx = self._get(fid)
        members = [r for r in self.records if r.fixture == fid]
        if not members:
            return []
        out: list[Suggestion] = []
        base = KIND_NAMES.get(fx.kind, "Fixture")
        rooms = _shares(self._credited_rooms(members), len(members))
        ranked = sorted(rooms.items(), key=lambda kv: -kv[1][0])
        several = [(room, share) for room, (n, share) in ranked if share >= ROOM_SPLIT_SHARE and n >= MIN_ROOM_USES]
        if len(several) >= 2:
            said = " and ".join(f"{room} ({share:.0%})" for room, share in several)
            out.append(Suggestion("split_by_room", f"Its uses come from {said}: one fixture per room?",
                                  share=sum(share for _, share in several)))
        elif ranked and ranked[0][1][1] >= ROOM_SHARE:
            room, (_, share) = ranked[0]
            name = self._free_name_like(f"{room} {base}", fid)
            out.append(Suggestion("name", f"{share:.0%} of its uses are in {room}: name it {name}?", share=share,
                                  name=name, room=room))
        names = {h.entity_id: h.name for h in hints.appliances} if hints else {}
        now = set(names) if hints else None  # (only appliances set up now: a removed one lingers in older contexts)
        for key in sorted({k for r in members for k in r.context if k not in OWN_KEYS and (now is None or k in now)}):
            on = sum(1 for r in members if r.context.get(key) == "on") / len(members)
            seen = [r for r in self.records if key in r.context]
            base_on = sum(1 for r in seen if r.context[key] == "on") / len(seen) if seen else 0.0
            n = len(members)
            z = (on - base_on) * n / math.sqrt(n * base_on * (1 - base_on)) if 0 < base_on < 1 else 0.0
            if on >= APPLIANCE_SHARE and z >= APPLIANCE_Z:
                name = names.get(key, key)
                out.append(Suggestion("appliance", f"{on:.0%} of its uses start while {name} runs: it is {name}?",
                                      share=on, name=self._free_name_like(name, fid), entity_id=key))
        return out

    def remove(self, fid: str) -> None:
        """A fixture kept by mistake: it goes, and its uses are unsorted again (even ones moved to it by hand)."""
        self._get(fid)
        for r in self.records:
            if r.fixture == fid:
                r.fixture, r.pinned = None, False
        del self.fixtures[fid]

    def move_room(self, fid: str, room: str, into: str | None, name: str | None = None) -> Fixture:
        """A fixture's uses credited to one room are another kept fixture's (kitchen uses that landed in a bathroom
        faucet, which runs the same way): they move there, and its shape goes along so they stay. With no `into`,
        they make a new kept fixture of the same kind, named `name` (a guest bathroom's faucet)."""
        fx = self._get(fid)
        if into is None:
            target = Fixture(id=self._fixture_id(), name=self._free_name_like(name or f"{room} Fixture"), kind=fx.kind,
                             parts=[], confirmed=True)
            self.fixtures[target.id] = target
            into = target.id
        else:
            target = self._get(into)
        members = [r for r in self.records if r.fixture == fid]
        credited = self._credited_rooms(members)
        moved = [r for r in members if credited.get(r.id) == room]
        if not moved:
            raise FixtureError(f"none of {fx.name}'s uses are in {room}")
        # (the person said so: they stay there, pinned -- unpinned, the next regroup sorted them back by shape and the
        # move was offered again, and again, 2026-11-30)
        for r in moved:
            r.fixture, r.pinned = into, True
        # (a shape only for the moved uses the target doesn't fit yet; copying every part of the fixture they came from
        # each time doubled its parts at every move: 29 on one house's kitchen faucet)
        new = [r.point for r in moved if not target.parts or target.distance(r.point) > JOIN]
        if new:
            target.parts.append(_fit_part(new) if len(new) >= 3 else Part(new[0]))
        return target

    def taught(self, rid: str, fid: str | None = None, name: str | None = None, kind: str | None = None,
               adopt: str | None = None) -> Fixture:
        """A person ran one fixture on its own to teach it: the use is that fixture's (kept), and the fixture's shape is
        fitted again with it. With a name and no fixture: a new kept fixture, made from this use -- or, with `adopt`,
        the unnamed group of uses like it (`lookalikes`), which takes the name and keeps its uses."""
        rec = next((r for r in self.records if r.id == rid), None)
        if rec is None:
            raise FixtureError(f"no use {rid}")
        if fid is None:
            if not name:
                raise FixtureError("teach a fixture, or name a new one")
            kind = kind or guess_kind(rec.flow, rec.duration)
            if adopt is not None:
                fx = self._get(adopt)
                fx.name, fx.kind, fx.confirmed = self._free_name_like(name, fx.id), kind, True
                fx.parts.append(_taught_part(rec, kind))
            else:
                fx = Fixture(id=self._fixture_id(), name=self._free_name_like(name), kind=kind,
                             parts=[_taught_part(rec, kind)], confirmed=True)
                self.fixtures[fx.id] = fx
        else:
            fx = self._get(fid)
            fx.confirmed = True
            if fx.distance(rec.point) > JOIN:  # a shape it hadn't shown: a part of its own
                fx.parts.append(_taught_part(rec, fx.kind))
        rec.fixture, rec.pinned = fx.id, True
        self._refit([fx])
        return fx

    def lookalikes(self, rid: str, kept: bool, room: str | None = None, but: str | None = None) -> list[str]:
        """The fixtures a use fits, nearest first: the kept ones, or the groups nobody named. With a room, only those of
        it: a kept one named for it, a group most of whose uses are in it."""
        rec = next((r for r in self.records if r.id == rid), None)
        if rec is None:
            return []
        out = []
        for f in self.fixtures.values():
            if f.id == but or f.ignored or f.confirmed != kept or (d := f.distance(rec.point)) > JOIN:
                continue
            if room is not None:
                if kept and not f.name.casefold().startswith(room.casefold() + " "):
                    continue
                if not kept:
                    shares = self.room_shares(f.id)
                    if not shares or shares[0][0] != room or shares[0][1] < ADOPT_ROOM_SHARE:
                        continue
            out.append((d, f.id))
        return [fid for _, fid in sorted(out)]

    def room_named(self, name: str | None) -> str | None:
        """The room a fixture's name starts with ("Kitchen Fridge Dispenser": Kitchen), of the rooms Flowprint knows."""
        if not name:
            return None
        low = name.casefold()
        rooms = set(self.inventory)
        for r in self.records:
            rooms |= _active(r)
        return max((room for room in rooms if low.startswith(room.casefold() + " ")), key=len, default=None)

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

    def room_shares(self, fid: str) -> list[tuple[str, float]]:
        """The rooms a fixture's uses are credited to, and each one's share of its uses, biggest first."""
        members = self.uses_of(fid)
        return [(room, share) for room, (_, share) in
                sorted(_shares(self._credited_rooms(members), len(members)).items(), key=lambda kv: -kv[1][0])]

    def credited_rooms(self, members: list[Record], any_room: bool = False) -> dict[str, str]:
        """The room each of these uses is credited to (uses credited to none are left out). With any_room, also rooms
        that have no fixture of their kind: the evidence that a fixture's kind is wrong."""
        return self._credited_rooms(members, any_room)

    def may_have(self, room: str, kind: str) -> bool:
        """Whether a fixture of this kind can be in this room: as the person said, else as its name says."""
        if kind not in INVENTORY_KINDS:
            return True
        said = self.inventory.get(room)
        if said is not None:
            return said.get(kind, 0) > 0
        if kind not in BATHROOM_KINDS:
            return True
        low = room.casefold()
        return any(w in low for w in BATHROOM_WORDS) or any(
            f.confirmed and not f.ignored and f.kind in BATHROOM_KINDS and f.name.casefold().startswith(low + " ")
            for f in self.fixtures.values())

    def tank_busy(self, t: float) -> bool:
        """A big draw (TANK_BUSY_L or more) ended within TANK_BUSY_S before t: the water heater is still recovering."""
        return any(r.volume >= TANK_BUSY_L and t - TANK_BUSY_S <= r.end < t for r in self.records)

    def not_found(self) -> list[dict]:
        """What the person said a room has that no kept fixture is yet: a sink, a toilet, a shower, a bath, and each of
        its other fixtures by name. (A kept fixture counts for its room by its name, "Hall Bath Faucet"; two sinks of
        one room may well be one fixture, so a kind kept once there counts as found. An other fixture is found when a
        kept one has its name: "Kitchen Fridge Dispenser".)"""
        kept = [f for f in self.fixtures.values() if f.confirmed and not f.ignored]
        out = []
        for room, kinds in sorted(self.inventory.items()):
            pre = room.casefold() + " "
            for kind in ("toilet", "shower", "bath", "faucet"):
                n = kinds.get(kind, 0)
                if n and not any(f.kind == kind and f.name.casefold().startswith(pre) for f in kept):
                    out.append({"room": room, "kind": kind, "count": n})
            for other in other_names(kinds.get(OTHERS)):
                name = f"{room} {other}"
                if not any(f.name.casefold() == name.casefold() for f in kept):
                    out.append({"room": room, "kind": other_kind(other), "count": 1, "name": name})
        return out

    def _credited_rooms(self, members: list[Record], any_room: bool = False) -> dict[str, str]:
        """The room each of a fixture's uses is credited to (uses credited to none are left out): never a room that
        has no fixture of its kind."""
        if not members:
            return {}
        fx = self.fixtures.get(members[0].fixture) if members[0].fixture and not any_room else None
        kind = fx.kind if fx is not None else None

        def can(room: str) -> bool:
            return kind is None or self.may_have(room, kind)
        house = Counter(room for r in self.records for room in _active(r))
        mine = Counter(room for r in members for room in _active(r))
        lift = {room: (mine[room] / len(members)) / (house[room] / len(self.records)) for room in mine}
        out = {}
        for r in members:
            if r.context.get(AFTER) and can(r.context[AFTER]):
                out[r.id] = r.context[AFTER]
                continue
            humid = {room for room in _rooms(r, HUMID) if can(room)}
            if len(humid) == 1 and r.duration >= SHOWER_MIN_S:
                out[r.id] = humid.pop()
                continue
            typical = [room for room in _active(r) if lift[room] >= 1.0 - 1e-9 and can(room)]  # (1.0 exactly can round under)
            if not typical:
                continue
            latest = r.context.get(ROOM)
            out[r.id] = latest if latest in typical else max(typical, key=lambda room: lift[room])
        return out

    def _profiles(self, fixtures) -> dict[str, tuple[int, dict[str, Counter]]]:
        """Each fixture's count of uses, and how often each hint said what among them (each active room apart)."""
        ids = {f.id for f in fixtures}
        out: dict[str, tuple[int, dict[str, Counter]]] = {fid: (0, defaultdict(Counter)) for fid in ids}
        for r in self.records:
            if r.fixture in ids:
                n, counts = out[r.fixture]
                for room in _active(r):
                    counts[ROOMS][room] += 1
                for key in (SPOTS, SPOTS_EMPTY):
                    for spot in _rooms(r, key):
                        counts[key][spot] += 1
                for k, v in r.context.items():
                    if k not in _NOT_VALUES:
                        counts[k][v] += 1
                out[r.fixture] = (n + 1, counts)
        return out

    def alternatives(self, rec: Record, most: int = 3) -> list[str]:
        """The other kept fixtures a use fits as well, likeliest first: what else it could have been."""
        kept = [f for f in self.fixtures.values() if f.confirmed and not f.ignored]
        # (a look-alike of another room's still: the room sensor may have been wrong)
        return [fid for fid in self._fits(rec, kept, self._profiles(kept), by_room=False) if fid != rec.fixture][:most]

    def _place(self, rec: Record, fixtures, profiles) -> str | None:
        """The fixture a use belongs to: the appliance whose own meter counted it; else the nearest it fits, or among
        look-alikes, the one its hints match."""
        if rec.context.get(REFILL):  # (a top-up: no faucet's or toilet's; only a kept machine's, small use or other
            # made of top-ups -- an ice maker the refills alert caught, kept as one, so it quiets the alert)
            homes = [f for f in fixtures if f.id in self._refill_homes()]
            fits = self._fits(rec, homes, profiles) if homes else []
            return fits[0] if fits else None
        if (fid := self._fill_fixture(rec)) and any(f.id == fid for f in fixtures):
            self._fit_fill(fid, rec)
            return fid
        for key in self.meters:
            if rec.context.get(key) == "on" and (fid := self._meter_fix(key)) and any(f.id == fid for f in fixtures):
                return fid
        if humid := self._humid_shower(rec, fixtures):
            return humid
        fits = self._fits(rec, fixtures, profiles)
        kept = bool(fits) and (fx := self.fixtures.get(fits[0])) is not None and fx.confirmed
        if not kept and (twice := self._double_flush(rec, fixtures)):
            return twice
        return fits[0] if fits else None

    def _shower_not_bath(self, near: list, rec: Record) -> list:
        """(0.2.41) Of the kept fixtures a use fits, a bath whose room's kept shower it fits too goes, when the use ran
        unsteady (BATH_STEADY): a shower started at the tub spout."""
        if rec.peak <= BATH_STEADY * rec.flow:
            return near
        rooms = self._room_names()

        def room(f: Fixture) -> str | None:
            low = f.name.casefold()
            return max((r for r in rooms if low.startswith(r.casefold() + " ")), key=len, default=None)

        showers = {room(f) for f, _ in near if f.kind == "shower" and f.confirmed and not f.ignored} - {None}
        return [(f, d) for f, d in near if not (f.kind == "bath" and f.confirmed and room(f) in showers)]

    def _double_flush(self, rec: Record, fixtures) -> str | None:
        """(0.2.40) A kept toilet flushed twice (or its handle held): its own flow, twice as long as one of its flushes
        -- half the use fits it -- when its bathroom is the only one anyone was in as the use started. Two toilets
        flushed at once run at twice the flow (no half fits); one after the other look the same as one flushed twice,
        so another bathroom with someone in it leaves the use unsure. A washer's fill runs like one too: not while an
        appliance runs. On one house a guest bathroom's toilet, 1.3 gal in 29 s a flush, ran 2.6 gal in 50-60 s most
        mornings and went to a toilet candidate no one kept."""
        if any(rec.context.get(k) == "on" for k in (*self.appliances, *self.meters)):
            return None
        present = _rooms(rec, ROOMS) or ({rec.context[ROOM]} if rec.context.get(ROOM) else set())
        baths = {r for r in present if any(w in r.casefold() for w in BATHROOM_WORDS)}
        if len(baths) != 1:
            return None
        room = next(iter(baths)).casefold()
        half = fingerprint(rec.flow, rec.duration / 2)
        toilets = self._toilet_rooms()
        found = [f.id for f in fixtures if f.id in toilets and toilets[f.id].casefold() == room
                 and f.distance(half) <= JOIN]
        return found[0] if len(found) == 1 else None

    def shape_cost(self, flow: float, duration: float) -> float | None:
        """(0.2.35) How unlike the fixtures the house kept a use of this flow (L/min) and duration (s) is, in nats: of
        their parts, the least of half its squared distance in spreads plus how much wider the part is than the
        narrowest (a part spread over every flow says little of any one use). None when the house kept none. The
        splitter weighs the ways to explain a run by it."""
        p = fingerprint(flow, duration)
        least = None
        for f in self.fixtures.values():
            if f.confirmed and not f.ignored:
                for part in f.parts:
                    c = part.distance(p) ** 2 / 2 + math.log(part.spread[0] * part.spread[1] / MIN_SPREAD ** 2)
                    least = c if least is None else min(least, c)
        return least

    def _humid_shower(self, rec: Record, fixtures) -> str | None:
        """The kept shower or bath of the one room whose humidity rose for a use as long as a shower, when the use is
        near its shape (HUMID_JOIN): humidity rises for a shower there and nowhere else."""
        humid = _rooms(rec, HUMID)
        if len(humid) != 1 or rec.duration < SHOWER_MIN_S:
            return None
        pre = next(iter(humid)).casefold() + " "
        near = [(f.distance(rec.point), f.id) for f in fixtures if f.confirmed and not f.ignored
                and f.kind in ("shower", "bath") and f.name.casefold().startswith(pre)]
        near = [x for x in near if x[0] <= HUMID_JOIN]
        if near and rec.peak > BATH_STEADY * rec.flow and any(self.fixtures[i].kind == "shower" for _, i in near):
            near = [x for x in near if self.fixtures[x[1]].kind == "shower"]
        return min(near)[1] if near else None

    def settle_humid(self, rec: Record) -> bool:
        """(0.2.34) A shower, known once its room's humidity rose: the use is that room's shower or bath (unless a
        person put it somewhere, or a meter or a fill says whose it is). True if it moved."""
        if rec.pinned or self._fill_fixture(rec) is not None or any(rec.context.get(k) == "on" for k in self.meters):
            return False
        fid = self._humid_shower(rec, list(self.fixtures.values()))
        if fid is None or rec.fixture == fid:
            return False
        rec.fixture = fid
        return True

    def meter_fixture(self, key: str) -> str | None:
        """The kept appliance a meter is: the one with the most uses it claimed (METER_MIN_USES or more)."""
        counts = Counter(r.fixture for r in self.records if r.context.get(key) == "on" and r.fixture)
        best = [(n, fid) for fid, n in counts.items() if (f := self.fixtures.get(fid)) is not None and f.confirmed
                and not f.ignored and f.kind == "appliance" and n >= METER_MIN_USES]
        return max(best)[1] if best else None

    def _refill_homes(self) -> set[str]:
        """The kept appliances, small uses and others that hold mostly top-ups (REFILL): where a top-up may go."""
        memo = getattr(self, "_memo", None)
        if memo is not None and "refill_homes" in memo:
            return memo["refill_homes"]
        n, marked = Counter(), Counter()
        for r in self.records:
            if r.fixture:
                n[r.fixture] += 1
                marked[r.fixture] += bool(r.context.get(REFILL))
        out = {fid for fid, k in marked.items() if 2 * k >= n[fid] and (f := self.fixtures.get(fid)) is not None
               and f.confirmed and f.kind in ("appliance", "small", "other", "irrigation")}
        if memo is not None:
            memo["refill_homes"] = out
        return out

    def refills(self, records: list[Record]) -> None:
        """These uses were a leaking toilet's top-ups (engine.leaks): each says so, and leaves the fixture it went to (a
        person's pin stays). (A top-up of a kept appliance, small use or other was never one: the alert excuses it.)"""
        for r in records:
            r.context[REFILL] = "on"
            if not r.pinned:
                r.fixture = None

    def not_claimable(self, rec: Record) -> bool:
        """A use a meter never claims: one a person put somewhere; another appliance's fill, by its power (0.2.26); a
        kept shower's or bath's whose bathroom's humidity rose (its air says it ran there), or, in a bathroom whose air
        Flowprint doesn't read, when someone was in it or no room said where anyone was; a kept toilet's when someone was
        in its bathroom or no room said where anyone was. (0.2.37: on one house, 2026-12-09 to 12-11, the washer's 6 gal
        fills ran like a short shower and its 3 gal ones like a flush, went to the Master's shower and toilet with
        no one, or no air, there, and its meter could take none of them back: Laundry came to 55-74 % of it.)"""
        fx = self.fixtures.get(rec.fixture) if rec.fixture else None
        if rec.pinned or self._fill_fixture(rec) is not None:
            return True
        if fx is None or not fx.confirmed or fx.kind not in BATHROOM_KINDS:
            return False
        room = self.room_named(fx.name)
        if room is None:
            return True
        if fx.kind != "toilet" and room in self.humid_rooms:
            return room in _rooms(rec, HUMID)
        active = _active(rec)
        return not active or room in active

    def claimed(self, key: str, ids: set[str]) -> list[Record]:
        """A meter claimed these uses (`meter_claims`): each says so, and goes to the meter's appliance unless a person
        put it elsewhere. Returns the uses that moved."""
        moved = []
        for r in self.records:
            if r.id in ids and r.context.get(key) != "on":
                r.context[key] = "on"
        fid = self.meter_fixture(key)
        for r in self.records:
            if r.id in ids and fid and not r.pinned and r.fixture != fid and self._fill_fixture(r) is None:
                r.fixture = fid
                moved.append(r)
        return moved

    def _fits(self, rec: Record, fixtures, profiles, by_room: bool = True) -> list[str]:
        """Every fixture a use fits, likeliest first (by_room: the use's room settles look-alikes, `_room_kept`)."""
        p = rec.point
        near = self._spot_kept([(f, f.distance(p)) for f in fixtures if f.distance(p) <= JOIN
                                and not (f.kind == "faucet" and _flow(rec) > FAUCET_MAX_LPM)], rec.context)
        near = self._shower_not_bath(near, rec)
        if by_room:
            near = self._room_kept(self._appliance_kept(self._meter_kept(near, rec), rec), rec, fixtures)
        if len(near) <= 1:
            return [f.id for f, _ in near]
        values = _values(profiles)
        return [f.id for f, _ in sorted(near, key=lambda fd: _score(fd[0], fd[1], rec.context, profiles, values))]

    def to_verify(self, now: float, most: int = 10, skip: set[str] | None = None) -> list[tuple[Record, list[str]]]:
        """The recent uses Flowprint is least sure of, least sure first: each with the kept fixtures it could be, the
        one it chose first. Not a use a person placed, nor one an appliance's own meter claimed."""
        kept = [f for f in self.fixtures.values() if f.confirmed and not f.ignored]
        profiles = self._profiles(kept)
        values = _values(profiles)
        found = []
        for r in self.records:
            if r.pinned or r.start < now - VERIFY_DAYS * 86400 or (skip and r.id in skip) or any(
                    r.context.get(k) == "on" for k in self.meters):
                continue
            near = [(f, f.distance(r.point)) for f in kept if f.distance(r.point) <= JOIN]
            if len(near) < 2:
                continue
            scored = sorted((_score(f, d, r.context, profiles, values), f.id) for f, d in near)
            own = r.fixture if any(fid == r.fixture for _, fid in scored) else scored[0][1]
            mine = next(sc for sc, fid in scored if fid == own)
            gap = min(sc for sc, fid in scored if fid != own) - mine
            if gap < VERIFY_GAP:
                found.append((gap, r.start, r, [own, *[fid for _, fid in scored if fid != own][:3]]))
        found.sort(key=lambda x: (x[0], -x[1]))
        return [(r, ids) for _, _, r, ids in found[:most]]

    def habits(self, fid: str) -> dict[str, dict[str, float]]:
        """When a fixture's uses come: the share of them in each part of the day, on weekdays and weekends, and with
        how many people home (of its uses that say)."""
        out: dict[str, dict[str, float]] = {}
        uses = self.uses_of(fid)
        for key in (WHEN, DAY, PEOPLE):
            c = Counter(r.context[key] for r in uses if r.context.get(key))
            total = sum(c.values())
            if total:
                out[key] = {v: round(n / total, 3) for v, n in c.most_common()}
        return out

    def guess_live(self, flow: float, elapsed: float, context: dict[str, str] | None = None, most: int = 4) -> list[str]:
        """The kept fixtures a use still running could be, likeliest first: water flowing at `flow` (L/min) for
        `elapsed` seconds so far. Its length isn't known yet, so only its flow counts, and a fixture whose uses would
        all have ended by now is left out. The hints count as for a finished use."""
        kept = [f for f in self.fixtures.values() if f.confirmed and not f.ignored]
        x = math.log(max(flow, 0.01)) / FLOW_UNIT
        near = []
        for f in kept:
            if f.kind == "faucet" and flow > FAUCET_MAX_LPM:
                continue
            d = min((abs(x - p.center[0]) / max(p.spread[0], MIN_SPREAD) for p in f.parts
                     if elapsed <= math.exp((p.center[1] + JOIN * max(p.spread[1], MIN_SPREAD)) * DURATION_UNIT)),
                    default=math.inf)
            if d <= JOIN:
                near.append((f, d))
        near = self._spot_kept(near, context or {})
        profiles = self._profiles(kept)
        values, ctx = _values(profiles), dict(context or {})
        return [f.id for f, _ in sorted(near, key=lambda fd: _score(fd[0], fd[1], ctx, profiles, values))][:most]

    def _meter_kept(self, near: list, rec: Record) -> list:
        """(0.2.23) Not an appliance whose own meter didn't count the use: the meter counts all its water, so a use it
        didn't claim isn't its. (Claimed by 0.2.17, the house's washer-dryer had hundreds of uses, and took toilet
        flushes shaped a little like its fills, the washer idle.)"""
        gone = {fid for key in self.meters if rec.context.get(key) != "on" and (fid := self._meter_fix(key))}
        return [(f, d) for f, d in near if f.id not in gone] if gone else near

    def _fill_fixture(self, rec: Record) -> str | None:
        """(0.2.26) The kept appliance this use is a fill of (FILL: its power dipped, or a run started, as it ran like a
        fill), unless that appliance has its own meter (the meter says which uses are its)."""
        if not rec.context.get(FILL) or rec.pinned:
            return None
        metered = {self._meter_fix(k) for k in self.meters}
        names = {f.name.casefold(): f.id for f in self.fixtures.values()
                 if f.confirmed and not f.ignored and f.kind == "appliance" and f.id not in metered}
        for key in _rooms(rec, FILL):
            if (name := self.appliances.get(key)) and (fid := names.get(name.casefold())):
                return fid
        return None

    def _fill_active(self) -> set[str]:
        """The appliances some of whose uses are fills its power showed (worked out once a regroup, as _meter_fix)."""
        memo = getattr(self, "_memo", None)
        if memo is not None and "fill" in memo:
            return memo["fill"]
        found = {fid for r in self.records if r.context.get(FILL) and (fid := self._fill_fixture(r))}
        if memo is not None:
            memo["fill"] = found
        return found

    def _fit_fill(self, fid: str, rec: Record) -> None:
        """A fill the appliance's shape doesn't take yet becomes a part of it (the dishwasher had learned a trickle)."""
        fx = self.fixtures[fid]
        if fx.distance(rec.point) > JOIN:
            fx.parts.append(Part(rec.point))

    def settle_fill(self, rec: Record) -> bool:
        """An appliance's fill, known once its power after the use is: the use is the appliance's. True if it moved."""
        fid = self._fill_fixture(rec)
        if fid is None or rec.fixture == fid:
            return False
        self._fit_fill(fid, rec)
        rec.fixture = fid
        return True

    def _appliance_kept(self, near: list, rec: Record) -> list:
        """(0.2.25) An appliance whose own hint (its power, its "running") was off isn't the one that used the water;
        one that was on, and the use fits, is: of the fixtures it fits, only the running appliances stay. (On one house
        the dishwasher's fills, a 4-minute trickle, went to the kitchen faucet's 634 uses over its 9, its circuit on.)
        An appliance is the kept fixture named as its hint is ("Dishwasher")."""
        if not self.appliances or len(near) <= 1:
            return near
        by_name = {f.name.casefold(): f.id for f, _ in near if f.confirmed and not f.ignored and f.kind == "appliance"}
        on, off = set(), set()
        for key, name in self.appliances.items():
            if (fid := by_name.get(name.casefold())) is not None and key in rec.context:
                (on if rec.context[key] == "on" else off).add(fid)
        # (0.2.26) an appliance whose fills its power shows (some of its uses are FILL's): a use at a sink's flow or more
        # is its only by its power's dip (_fill_fixture) -- a sink runs like a dishwasher's fill, and someone at it
        # while the dishwasher runs is no fill of the dishwasher's; only a trickle beside a fill joins it by running
        secs = rec.duration or 1.0
        if rec.volume / secs * 60 >= FILL_LPM[0]:
            filled = self._fill_fixture(rec)
            off |= {fid for fid in self._fill_active() if fid != filled}
            on &= {filled}
        kept = [(f, d) for f, d in near if f.id not in off - on] or near
        running = [(f, d) for f, d in kept if f.id in on]
        return running or kept

    def _meter_fix(self, key: str) -> str | None:
        """meter_fixture -- worked out once a regroup (which asks it for every use), else each time: what it says
        changes with the uses' contexts (0.2.26 kept it across a reread's new contexts, and lost the washer's uses)."""
        if (memo := getattr(self, "_memo", None)) is not None:
            if ("meter", key) not in memo:
                memo["meter", key] = self.meter_fixture(key)
            return memo["meter", key]
        return self.meter_fixture(key)

    def _room_kept(self, near: list, rec: Record, fixtures=()) -> list:
        """(0.2.20) Of look-alikes -- kept fixtures of one kind, each named for its room, that a use fits alike -- the
        one named for the use's room: its room decides, as the use comes in, what Check kept fixtures would otherwise
        offer to move later. Its room: a toilet's flush just before, else the one room whose humidity rose for a long
        use, else the room someone was in. Nothing is pinned: a better word later moves it again.

        (0.2.36) The room's own fixture of a look-alike's kind counts as fitting out to ROOM_JOIN, when every
        look-alike of that kind it fits is of a room no one was in as the use started.

        (0.2.42) Two showers at once: when a use as long as a shower saw several rooms' humidity rise, the room someone
        was seen in last says nothing of which it was, so the look-alike showers and baths of those rooms all stay, for
        the shape and the rest of the hints to settle. On one house a second shower, 0.6 from its own shower's shape,
        went to the other bathroom's."""
        if not (room := _use_room(rec)):
            return near
        pre = room.casefold() + " "
        near = near + self._room_own(near, rec, fixtures, pre)
        if len(near) <= 1:
            return near
        mine = {f.kind for f, _ in near if f.confirmed and not f.ignored and f.name.casefold().startswith(pre)}
        if not mine:
            return near
        rooms = self._room_names()
        humid = _rooms(rec, HUMID) if rec.duration >= SHOWER_MIN_S and not rec.context.get(AFTER) else set()
        steamed = tuple(r.casefold() + " " for r in humid) if len(humid) > 1 and room in humid else ()
        return [(f, d) for f, d in near if not (
            f.confirmed and f.kind in mine and not f.name.casefold().startswith(pre)
            and not (f.kind in ("shower", "bath") and steamed and f.name.casefold().startswith(steamed))
            and any(f.name.casefold().startswith(r.casefold() + " ") for r in rooms))]

    def _room_own(self, near: list, rec: Record, fixtures, pre: str) -> list:
        """(0.2.36) The use's room's kept fixtures it fits only out to ROOM_JOIN, of each kind whose look-alikes it fits
        (within JOIN) are all named for another room, none of which was active as the use started."""
        if not near or not fixtures:
            return []
        rooms, active = self._room_names(), {r.casefold() for r in _active(rec)}

        def elsewhere(f: Fixture) -> bool:  # (named for another room, which no one was in)
            name = f.name.casefold()
            here = next((r.casefold() for r in rooms if name.startswith(r.casefold() + " ")), None)
            return here is not None and here + " " != pre and here not in active

        kinds = {f.kind for f, _ in near if f.confirmed and not f.ignored}
        kinds = {k for k in kinds if all(elsewhere(f) for f, _ in near if f.kind == k)}
        have, p = {f.id for f, _ in near}, rec.point
        return [(f, d) for f in fixtures
                if f.id not in have and f.confirmed and not f.ignored and f.kind in kinds
                and f.name.casefold().startswith(pre) and JOIN < (d := f.distance(p)) <= ROOM_JOIN
                and not (f.kind == "faucet" and _flow(rec) > FAUCET_MAX_LPM)]

    def _room_names(self) -> set[str]:
        """The rooms the house's uses and its inventory know (kept until the uses change)."""
        n = len(self.records)
        if getattr(self, "_rooms_at", None) != n:
            names = set(self.inventory)
            for r in self.records:
                names |= _active(r)
            self._rooms_cache, self._rooms_at = names, n
        return self._rooms_cache

    def _spot_kept(self, near: list, context: dict[str, str]) -> list:
        """The fixtures a use fits, less any whose spot no one was at (SPOTS_EMPTY) -- unless that leaves none: a
        radar may miss someone, and a use that fits only that fixture stays its."""
        gone = {self.spot_fixtures[sp] for sp in _rooms_of(context, SPOTS_EMPTY) if sp in self.spot_fixtures}
        if not gone:
            return near
        kept = [(f, d) for f, d in near if f.id not in gone]
        return kept or near

    def _prune_parts(self, fixtures: list[Fixture]) -> None:
        """A part as near as MODES_MERGE to one before it goes (a copy), then a part none of a fixture's uses is nearest
        to (a shape its uses left: no use's distance to the fixture changes). A fixture keeps one part at least."""
        members: dict[str, list[Record]] = defaultdict(list)
        for r in self.records:
            if r.fixture is not None:
                members[r.fixture].append(r)
        for fx in fixtures:
            if len(fx.parts) <= 1 or not members.get(fx.id):
                continue
            # (a part as good as one before it -- its center within MODES_MERGE -- is that one: copies drifted apart)
            one: list[Part] = []
            for p in fx.parts:
                if not any(math.dist(p.center, q.center) <= MODES_MERGE for q in one):
                    one.append(p)
            fx.parts = one
            used = {fx.nearest_part(r.point) for r in members[fx.id]}
            fx.parts = [p for i, p in enumerate(fx.parts) if i in used] or fx.parts[:1]

    def _refit(self, fixtures: list[Fixture]) -> None:
        """Each part's center and spread again, from the uses nearest it."""
        for fx in fixtures:
            by_part: dict[int, list[tuple[float, float]]] = defaultdict(list)
            for r in self.records:
                if r.fixture == fx.id and not (fx.kind == "toilet" and fx.distance(r.point) > JOIN):
                    # (0.2.40: a toilet's double flush is its, but not its shape: one flush's stays one flush's)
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

    def _free_name_like(self, name: str, fid: str | None = None) -> str:
        """name, or name 2, 3... when another fixture has it."""
        taken = {f.name.casefold() for f in self.fixtures.values() if f.id != fid}
        out, n = name, 1
        while out.casefold() in taken:
            n += 1
            out = f"{name} {n}"
        return out

    def _free_name(self, kind: str) -> str:
        names = {f.name for f in self.fixtures.values()}
        base = KIND_NAMES[kind]
        n = 1
        while f"{base} {n}" in names:
            n += 1
        return f"{base} {n}"


# A TAUGHT USE says how fast a fixture runs; how long it ran is the person's choice (a countdown). Its part is the use's
# flow, a usual length for the kind, and a wide spread of lengths (about a sixth to six times it).
TAUGHT_SECONDS = {"faucet": 30.0, "small": 30.0, "shower": 480.0, "bath": 600.0}
TAUGHT_LENGTH_SPREAD = 3.0  # units (a sink taught: about 5 s to 3 min)


def _taught_part(rec: Record, kind: str) -> Part:
    flow_x, dur_x = rec.point
    if kind in TAUGHT_SECONDS:
        dur_x = math.log(TAUGHT_SECONDS[kind]) / DURATION_UNIT
    return Part((flow_x, dur_x), (MIN_SPREAD, TAUGHT_LENGTH_SPREAD))


def _values(profiles) -> dict[str, set[str]]:
    """Every value each hint took among the fixtures' uses."""
    values: dict[str, set[str]] = defaultdict(set)
    for _, counts in profiles.values():
        for k, c in counts.items():
            values[k].update(c)
    return values


def _score(f: Fixture, d: float, context: dict[str, str], profiles, values) -> float:
    """How unlikely a use with this context is to be this fixture's, d fingerprint units from it (lower is likelier)."""
    n, counts = profiles.get(f.id, (0, {}))
    s = d * d / 2 - math.log(n + 1)
    rooms = counts.get(ROOMS, Counter())
    active = _context_rooms(context)
    for room in values.get(ROOMS, set()) | active:  # each room, active or not, as its uses have it
        p = (rooms[room] + 1) / (n + 2)
        s -= math.log(p if room in active else 1 - p)
    # each spot the use's sensors said something of, someone there or no one, as its uses with word of it have it
    # (not its uses from before the spot's sensors reported: those say nothing)
    yes, no = counts.get(SPOTS, Counter()), counts.get(SPOTS_EMPTY, Counter())
    there = _rooms_of(context, SPOTS)
    for spot in there | _rooms_of(context, SPOTS_EMPTY):
        p = (yes[spot] + 1) / (yes[spot] + no[spot] + 2)
        s -= math.log(p if spot in there else 1 - p)
    for k, v in context.items():
        if k in _NOT_VALUES:
            continue
        c = counts.get(k, Counter())
        s -= math.log((c[v] + 1) / (n + len(values[k] | {v}) + 1))
    return s


# the context's keys that aren't a hint's value to count as is (rooms, spots and the rest each counted their own way)
_NOT_VALUES = (ROOM, ROOMS, FANS, HOT_RATE, HUMID, AFTER, SPOTS, SPOTS_EMPTY, FILL)


def _rooms_of(context: dict[str, str], key: str) -> set[str]:
    return set(context[key].split(",")) if context.get(key) else set()


def _context_rooms(context: dict[str, str]) -> set[str]:
    out = set()
    for key in (ROOMS, HUMID):
        if context.get(key):
            out |= set(context[key].split(","))
    if not out and context.get(ROOM):
        out.add(context[ROOM])
    return out


def _flow(rec: Record) -> float:
    """How fast it ran (L/min): its volume over its length (a short use's own flow can read high on the meter's ramp)."""
    return rec.volume / max(rec.duration, 1.0) * 60


def _use_room(rec: Record) -> str | None:
    """The room a use was in, as surely as the hints say: a kept toilet's flush just before, the one room whose
    humidity rose for a use as long as a shower, or the room someone was in."""
    if rec.context.get(AFTER):
        return rec.context[AFTER]
    humid = _rooms(rec, HUMID)
    if len(humid) == 1 and rec.duration >= SHOWER_MIN_S:
        return next(iter(humid))
    return rec.context.get(ROOM) or None


def _rooms(rec: Record, key: str) -> set[str]:
    v = rec.context.get(key)
    return set(v.split(",")) if v else set()


def _active(rec: Record) -> set[str]:
    """The rooms active when a use started, and those whose humidity rose."""
    return _context_rooms(rec.context)



def _shares(credited: dict[str, str], total: int) -> dict[str, tuple[int, float]]:
    """Each room's count of the credited uses and share of all the fixture's uses."""
    c = Counter(credited.values())
    return {room: (n, n / total) for room, n in c.items()} if total else {}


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
