"""Recommendations: for each candidate fixture, the one thing to do with it, the names it would get, and how sure.

A person reviewing should be able to click straight through the sure ones. So each recommendation is whole:

- **keep** it, named for its room and kind ("Kitchen Faucet");
- **split** it by room, naming every result ("Master Bathroom Toilet", "Upstairs Bathroom Toilet", ...);
- **merge** it into a fixture already kept under the name it would get (more of "Master Bathroom Faucet");
- or call it the **appliance** whose running sensor it follows ("Laundry").

A fixture already kept is checked again too (`recheck`), as what Flowprint knows grows: one with no uses left is
**removed**; one an appliance turns out to follow is **added to** that appliance's fixture or **renamed** for it; one
still named for its shape ("Faucet 2") is **renamed** for its room, or **added to** the kept fixture of that name; and
one named for a room whose uses partly come from another room with its own fixture of that kind (kitchen uses in a
bathroom faucet that runs the same way) has those uses **moved** there. A fixture a person named for a room is never
merged into another room's.

Its confidence (high, medium, low) adds up the evidence: how many uses it has, how clearly its rooms speak, how
strongly an appliance follows it, and whether its hot water fits its kind (a shower is hot, a toilet cold). The
reasons say which evidence counted, in a person's words.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field

from .fixtures import (
    BATHROOM_KINDS,
    KIND_NAMES,
    MIN_ROOM_USES,
    ROOM_SPLIT_SHARE,
    Book,
    Fixture,
    FixtureError,
    Record,
    _shares,
)
from .hints import AFTER, COLD_BELOW, FANS, HOT_FROM, HOT_RATE, OWN_KEYS, REFILL, Hints

KEEP_ROOM = 0.5  # a room holding this share of a fixture's uses names it
SURE_ROOM = 0.7
MOVE_USES = 10
# A toilet, a shower or a bath is only ever a bathroom's: a room that has one (as the person said, or as its name says:
# Book.may_have). Their shape elsewhere is something else (a kitchen faucet run full, filling a pot).
SINK_ROOM_WORDS = ("kitchen", "laundry", "utility", "mud", "bar", "pantry", "garage")  # a room's uses in a fixture this many, whatever their share, are worth moving to that room's own
SPLIT_COVER = 0.75  # a split is sure when its rooms hold this share of the uses between them
APPLIANCE_SHARE = 0.6
APPLIANCE_Z = 4.0
SURE_APPLIANCE_Z = 6.0
FAN_SHARE = 0.6  # a room's exhaust fan running with this share of a fixture's uses vouches for the room
MANY_USES = 50
MIN_HOT_USES = 5
CONFIDENCE = ("low", "medium", "high")


@dataclass(slots=True)
class Recommendation:
    fixture_id: str
    action: str  # "keep", "split_by_room", "merge", "appliance"; for a kept fixture also "rename", "remove", "move"
    names: list[str]  # the name of each fixture it would make or join
    kind: str
    confidence: str  # "high", "medium", "low"
    reasons: list[str] = field(default_factory=list)
    rooms: list[str] = field(default_factory=list)  # for a split: the room of each name
    joins: list[str | None] = field(default_factory=list)  # each name's kept fixture it would join, if any
    entity_id: str | None = None  # for an appliance: its running sensor

    @property
    def text(self) -> str:
        """The recommendation in a sentence."""
        if self.action == "split_by_room":
            return f"Split it into {_and(self.names)}"
        if self.action == "merge":
            return f"Add it to {self.names[0]}"
        if self.action == "remove":
            return "Remove it"
        if self.action == "move":
            new = "" if self.joins and self.joins[0] else "a new "
            return f"Move its {self.rooms[0]} uses to {new}{self.names[0]}"
        if self.action == "rename":
            return f"Rename it {self.names[0]}"
        if self.action == "appliance":
            return f"It's {self.names[0]}" + (f" (add it to {self.names[0]})" if self.joins and self.joins[0] else "")
        return f"Keep it as {self.names[0]}"


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def hot_of(members: list[Record]) -> tuple[str | None, float | None]:
    """A fixture's hot water: "hot", "warm" or "cold" from its uses' median drop, and that drop (°C per liter)."""
    rates = []
    for r in members:
        try:
            rates.append(float(r.context[HOT_RATE]))
        except (KeyError, ValueError):
            continue
    if len(rates) < MIN_HOT_USES:
        return None, None
    med = statistics.median(rates)
    return ("cold" if med < COLD_BELOW else "hot" if med >= HOT_FROM else "warm"), med


def appliance_of(book: Book, members: list[Record], hints: Hints | None = None) -> tuple[str | None, float, float]:
    """The appliance whose running sensor most follows a fixture's uses: its key, the share and the z-score. Only an
    appliance set up now: a sensor removed from the hints lingers in older uses' contexts, and is no appliance of the
    house's any more (on one house, a dehumidifier's power was recommended as a faucet's new name)."""
    best: tuple[str | None, float, float] = (None, 0.0, 0.0)
    n = len(members)
    now = {h.entity_id for h in hints.appliances} if hints is not None else None
    keys = {k for r in members for k in r.context if k not in OWN_KEYS and (now is None or k in now)}
    for key in sorted(keys):
        on = sum(1 for r in members if r.context.get(key) == "on") / n
        seen = [r for r in book.records if key in r.context]
        base = sum(1 for r in seen if r.context[key] == "on") / len(seen) if seen else 0.0
        z = (on - base) * n / math.sqrt(n * base * (1 - base)) if 0 < base < 1 else 0.0
        if on >= APPLIANCE_SHARE and z >= APPLIANCE_Z and z > best[2]:
            best = (key, on, z)
    return best


def recommend(book: Book, fid: str, hints: Hints | None = None) -> Recommendation:
    fx = book.fixtures[fid]
    members = book.uses_of(fid)
    if not fx.confirmed and members and sum(1 for r in members if r.context.get(REFILL)) * 2 >= len(members):
        # (a leak's top-ups: never sure, whatever their shape -- kept as Small use they'd quiet the alert)
        return Recommendation(fid, "keep", [book._free_name_like("Ice Maker", fid)], "small", "low", [
            "these are the top-ups Repeated refills found: a toilet leaking into its bowl, most likely",
            ("keep it as Small use only if it's an ice maker or a water softener (that quiets the alert); "
             "if it's a toilet, fix its flapper and leave this be")])
    n = len(members)
    kind = fx.kind
    reasons: list[str] = []
    doubt = False  # re-kinded: a toilet's shape where there's no toilet; never sure

    def _level(s: int) -> str:
        level = _score_level(s)
        return "medium" if doubt and level == "high" else level
    score = 2 if n >= MANY_USES else 1 if n >= 15 else (-1 if n < 8 else 0)

    hot, _ = hot_of(members)
    if hot == "hot":
        reasons.append("it draws hot water")
        if kind in ("shower", "bath"):
            score += 1
        elif kind == "toilet":
            score -= 2
            reasons[-1] += ", which a toilet doesn't"
        elif kind == "other":
            kind = "shower" if statistics.median(r.duration for r in members) >= 180 else "faucet"
    elif hot == "cold":
        reasons.append("cold water only")
        if kind == "toilet":
            score += 1
        elif kind in ("shower", "bath"):
            score -= 2
            reasons[-1] += ", which a shower isn't"
    elif hot == "warm":
        reasons.append("some hot water, some cold")
    base = KIND_NAMES.get(kind, "Fixture")

    kept = {f.name.casefold(): f for f in book.fixtures.values() if f.confirmed and not f.ignored and f.id != fid}

    def joins(name: str, kind_: str) -> str | None:
        other = kept.get(name.casefold())
        return other.id if other is not None and other.kind == kind_ else None

    key, on, z = appliance_of(book, members, hints)
    if key is not None:
        names = {h.entity_id: h.name for h in hints.appliances} if hints else {}
        name = names.get(key, key)
        reasons.insert(0, f"{on:.0%} of its uses start while {name} runs")
        score += 2 if z >= SURE_APPLIANCE_Z else 1
        into = joins(name, "appliance")
        return Recommendation(fid, "merge" if into else "appliance", [name], "appliance", _level(score), reasons,
                              joins=[into], entity_id=key)

    credited = book.credited_rooms(members, any_room=True)  # (every room: a kind wrong for its room shows here)
    rooms = sorted(_shares(credited, n).items(), key=lambda kv: -kv[1][0])
    big = [(room, share) for room, (c, share) in rooms if share >= ROOM_SPLIT_SHARE and c >= MIN_ROOM_USES]
    main = [room for room, (c, share) in rooms if share >= ROOM_SPLIT_SHARE] or [rooms[0][0]] if rooms else []
    if kind in BATHROOM_KINDS and main and not any(book.may_have(room, kind) for room in main):
        # A toilet's shape where there is no toilet: what it really is, a sink's use most likely.
        room = rooms[0][0]
        was = base.lower()
        kind = "faucet" if any(w in room.casefold() for w in SINK_ROOM_WORDS) else "other"
        base = KIND_NAMES.get(kind, "Fixture")
        score -= 1
        doubt = True
        reasons.insert(0, f"a {was}'s flow and length, but in the {room}, which has no {was}")
    big = [(room, share) for room, share in big if book.may_have(room, kind)]
    rooms = [(room, cs) for room, cs in rooms if book.may_have(room, kind)]

    def fan_of(room: str, uses: list[Record]) -> None:
        """A room's exhaust fan running with most of these uses vouches for it."""
        nonlocal score
        ran = sum(1 for r in uses if room in r.context.get(FANS, "").split(",")) / len(uses) if uses else 0.0
        if ran >= FAN_SHARE:
            score += 1
            reasons.insert(1, f"the {room} fan ran with {ran:.0%} of them")

    if len(big) >= 2:
        cover = sum(share for _, share in big)
        score += 2 if cover >= SPLIT_COVER else 1 if cover >= 0.6 else 0
        reasons.insert(0, "its uses come from " + _and([f"{room} ({share:.0%})" for room, share in big]))
        names = [f"{room} {base}" for room, _ in big]
        return Recommendation(fid, "split_by_room", names, kind, _level(score), reasons,
                              rooms=[room for room, _ in big], joins=[joins(nm, kind) for nm in names])
    if rooms and rooms[0][1][1] >= KEEP_ROOM:
        room, (_, share) = rooms[0]
        score += 2 if share >= SURE_ROOM else 1
        reasons.insert(0, f"{share:.0%} of its uses are in {room}")
        fan_of(room, [r for r in members if credited.get(r.id) == room])
        name = f"{room} {base}"
        into = joins(name, kind)
        if into:
            return Recommendation(fid, "merge", [kept[name.casefold()].name], kind, _level(score), reasons,
                                  rooms=[room], joins=[into])
        return Recommendation(fid, "keep", [book._free_name_like(name, fid)], kind, _level(score), reasons,
                              rooms=[room], joins=[None])
    score -= 1
    reasons.insert(0, "no room stands out for it" if rooms else "no room sensor was active for its uses")
    if kind == "other":
        score -= 1
    return Recommendation(fid, "keep", [book._free_name_like(base, fid)], kind, _level(score), reasons,
                          joins=[None])


def _level(score: int) -> str:
    return _score_level(score)


def is_bathroom(book: Book, room: str) -> bool:
    """A room a toilet, a shower or a bath can be in."""
    return book.may_have(room, "toilet")


def _score_level(score: int) -> str:
    return "high" if score >= 3 else "medium" if score >= 1 else "low"


def apply(book: Book, rec: Recommendation, name: str | None = None, kind: str | None = None) -> list[Fixture]:
    """Do what a recommendation says (with a person's own name or kind, if they gave one). The fixtures it made or
    joined come back."""
    fid = rec.fixture_id
    kind = kind or rec.kind
    if rec.action == "remove":
        book.remove(fid)
        return []
    if rec.action == "move":
        return [book.move_room(fid, rec.rooms[0], rec.joins[0], name=rec.names[0])]
    if rec.action == "rename":
        fx = book.rename(fid, name or rec.names[0])
        book.set_kind(fid, kind)
        return [fx]
    if rec.action in ("keep", "appliance"):
        fx = book.rename(fid, name or rec.names[0])
        book.set_kind(fid, kind)
        return [fx]
    if rec.action == "merge":
        into = rec.joins[0]
        if into is None or into not in book.fixtures:
            raise FixtureError("the fixture to add it to is gone")
        return [book.merge(into, fid)]
    if rec.action == "split_by_room":
        into = {room: j for room, j in zip(rec.rooms, rec.joins, strict=True) if j and j in book.fixtures}
        out = book.split_by_room(fid, into=into)
        for fx in out:
            if fx.kind != kind and fx.id not in into.values():
                book.set_kind(fx.id, kind)
        return out
    raise FixtureError(f"unknown action {rec.action}")


def accept_sure(book: Book, hints: Hints | None, fixture_ids: list[str]) -> list[Recommendation]:
    """Apply every high-confidence recommendation among these candidates, biggest first. The ones applied come back."""
    done = []
    for fid in fixture_ids:
        fx = book.fixtures.get(fid)
        if fx is None or fx.confirmed or fx.ignored or not book.uses_of(fid):
            continue
        rec = recommend(book, fid, hints)
        if rec.confidence != "high":
            continue
        try:
            apply(book, rec)
        except FixtureError:
            continue
        done.append(rec)
    return done


def plan_sure(book: Book, hints: Hints | None, fixture_ids: list[str]) -> list[tuple[str, Recommendation]]:
    """What accepting the sure recommendations will do, each as it will be done: in order, each after the ones before
    it. Two candidates that are one kitchen faucet read "Keep it as Kitchen Faucet", then "Add it to Kitchen Faucet".
    Worked out on a copy of the book; the book itself is left as it is. Each comes back with the candidate's name."""
    copy = Book.from_dict(book.to_dict(), keep_days=book.keep_days)
    names = {fid: copy.fixtures[fid].name for fid in fixture_ids if fid in copy.fixtures}
    return [(names[rec.fixture_id], rec) for rec in accept_sure(copy, hints, fixture_ids)]


_SHAPE_NAME = re.compile("(" + "|".join(re.escape(n) for n in KIND_NAMES.values()) + r")( \d+)?")


def recheck(book: Book, fid: str, hints: Hints | None = None) -> Recommendation | None:
    """What to do now with a fixture already kept, if anything."""
    fx = book.fixtures[fid]
    members = book.uses_of(fid)
    if not members:
        return Recommendation(fid, "remove", [fx.name], fx.kind, "high",
                              ["it has no uses left: they all turned out to be other fixtures'"])
    n = len(members)
    base_score = 2 if n >= MANY_USES else 1 if n >= 15 else (-1 if n < 8 else 0)
    kept = {f.name.casefold(): f for f in book.fixtures.values() if f.confirmed and not f.ignored and f.id != fid}

    key, on, z = appliance_of(book, members, hints)
    if key is not None and fx.kind != "appliance":
        names = {h.entity_id: h.name for h in hints.appliances} if hints else {}
        name = names.get(key, key)
        reasons = [f"{on:.0%} of its uses start while {name} runs"]
        level = _level(base_score + (2 if z >= SURE_APPLIANCE_Z else 1))
        other = kept.get(name.casefold())
        if other is not None:
            return Recommendation(fid, "merge", [other.name], "appliance", level, reasons, joins=[other.id],
                                  entity_id=key)
        return Recommendation(fid, "rename", [book._free_name_like(name, fid)], "appliance", level, reasons,
                              entity_id=key)

    credited = book.credited_rooms(members)
    rooms = sorted(_shares(credited, n).items(), key=lambda kv: -kv[1][0])
    base = KIND_NAMES.get(fx.kind, "Fixture")
    rooms = [(room, cs) for room, cs in rooms if book.may_have(room, fx.kind)]
    if _SHAPE_NAME.fullmatch(fx.name):  # still named for its shape: name it for its room, or join that room's
        if not rooms or rooms[0][1][1] < KEEP_ROOM:
            return None
        room, (_, share) = rooms[0]
        name = f"{room} {base}"
        reasons = [f"{share:.0%} of its uses are in {room}"]
        level = _level(base_score + (2 if share >= SURE_ROOM else 1))
        other = kept.get(name.casefold())
        if other is not None and other.kind == fx.kind:
            return Recommendation(fid, "merge", [other.name], fx.kind, level, reasons, rooms=[room], joins=[other.id])
        if other is None:
            return Recommendation(fid, "rename", [book._free_name_like(name, fid)], fx.kind, level, reasons,
                                  rooms=[room])
        return None
    own = next((room for room, _ in rooms if fx.name.casefold().startswith(room.casefold())), None)
    if own is None:
        return None
    wet = {f.name.casefold() for f in book.fixtures.values() if f.confirmed and not f.ignored}
    for room, (count, share) in rooms:  # another room's uses: to that room's own fixture of this kind, or a new one
        if room == own or count < MIN_ROOM_USES:
            continue
        after = sum(1 for r in members if credited.get(r.id) == room and r.context.get(AFTER) == room)
        name = f"{room} {base}"
        other = kept.get(name.casefold())
        if other is not None and other.kind == fx.kind and (share >= ROOM_SPLIT_SHARE or count >= MOVE_USES):
            reasons = [f"{count} of its uses ({share:.0%}) are in {room}, which has its own {base.lower()}"]
            if after:
                reasons.append(f"{after} of them start right after a {room} flush")
            level = _level(base_score + (1 if share >= 0.3 or after >= MIN_ROOM_USES else 0))
            return Recommendation(fid, "move", [other.name], fx.kind, level, reasons, rooms=[room], joins=[other.id])
        if other is None and after >= MIN_ROOM_USES and any(n.startswith(room.casefold() + " ") for n in wet):
            reasons = [f"{after} of its uses start right after a {room} flush, and {room} has no {base.lower()} kept"]
            return Recommendation(fid, "move", [book._free_name_like(name, fid)], fx.kind, _level(base_score),
                                  reasons, rooms=[room], joins=[None])
    return None
