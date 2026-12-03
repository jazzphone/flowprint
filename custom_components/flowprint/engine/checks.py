"""Flowprint's self-check: what must stay true of the book however it learns, checked every night after it regroups.

Flowprint changes its mind all day: each use, each answer, each regroup. These are the guardrails it must stay within --
things that are true of water and of the house whatever was learned. Each one broken is a finding: a "problem" when it
can't be right (a rule failed, or something drifted), a "watch" when it may be fine but deserves a look. On one house
(2026-11-30) a change emptied the washer's fixture into the faucets for an evening; the first check below would have
said so that night.

  - meter: an appliance that counts its own water holds what it counted, day by day (within METER_AGREE), and its
    fixture holds only the uses its meter claimed.
  - faucet: no faucet holds a use faster than a faucet can run (FAUCET_MAX_LPM).
  - appliance: no appliance holds a use from while its own hint said it was off.
  - room: a toilet, shower or bath is kept only in a room said to have one; and a fixture named for a room with no
    toilet holds few uses shaped like a flush (FLUSH_SHARE).
  - sprawl: no fixture has grown more than MAX_PARTS parts.
  - unstable: tonight's regroup moved few of the last days' uses (UNSTABLE_SHARE; a leak's top-ups don't count).
  - unsorted: little of the last days' water is in no kept fixture (UNSORTED_SHARE).

The same checks run in the tests (tests/test_checks.py), and on a house's own book kept on disk (tools/check_book.py,
local/, never committed), so a change that breaks one fails before it ships.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from .fixtures import BATHROOM_KINDS, FAUCET_MAX_LPM, Book, Record, _flow
from .hints import REFILL
from .units import GPM

METER_AGREE = (0.7, 1.3)  # an appliance's day over what its meter counted
METER_MIN_L = 5 * GPM  # a day the meter counted this much or more is checked
METER_STRAY = 0.10  # at most this share of a meter's fixture's uses unclaimed, or its claims elsewhere
FLUSH_LPM = 1.8 * GPM  # a flush's shape: this fast or faster...
FLUSH_S = (20.0, 75.0)  # ...for about this long
FLUSH_SHARE = 0.10
MAX_PARTS = 24  # (a busy sink has 18 or so; a runaway had 50 to 1,200)
UNSTABLE_SHARE = 0.10
UNSORTED_SHARE = 0.15
DAYS = 7


@dataclass(slots=True)
class Finding:
    check: str
    severity: str  # "problem" or "watch"
    text: str
    fixture: str | None = None
    numbers: dict = field(default_factory=dict)


def _gal(liters: float) -> str:
    return f"{liters / GPM:.1f} gal"


def moved_share(book: Book, before: dict[str, str | None]) -> float | None:
    """The share of the uses in `before` (each use's fixture before tonight's regroup) in another fixture now. A leak's
    top-ups leaving for Top-ups (marked that night, engine.leaks) are the leak check's doing, not a restless regroup's:
    on one house (2026-12-02) a day's 150 of them read as 25% moved."""
    if not before:
        return None
    return sum(1 for r in book.records if r.id in before and before[r.id] != r.fixture
               and not r.context.get(REFILL)) / len(before)


def self_check(book: Book, now: float, *, meter_days: dict[str, dict[str, float]] | None = None,
               moved_share: float | None = None, timezone: str = "UTC") -> list[Finding]:
    """Every check, over the book as it is now (the last DAYS days for those about recent water)."""
    out: list[Finding] = []
    tz = ZoneInfo(timezone)
    since = now - DAYS * 86400
    kept = {f.id: f for f in book.fixtures.values() if f.confirmed and not f.ignored}
    uses: dict[str | None, list[Record]] = defaultdict(list)
    for r in book.records:
        uses[r.fixture].append(r)

    # meter: an appliance that counts its own water holds what it counted
    for key in sorted(book.meters):
        fid = book.meter_fixture(key)
        if fid is None or fid not in kept:
            claimed = sum(1 for r in book.records if r.context.get(key) == "on")
            if claimed >= 3:
                out.append(Finding("meter", "problem", f"{claimed} uses its meter counted, and no appliance holds them",
                                   numbers={"claimed": claimed}))
            continue
        name = kept[fid].name
        mine = [r for r in uses[fid] if not r.pinned]
        stray = sum(1 for r in mine if r.context.get(key) != "on")
        away = sum(1 for r in book.records if r.context.get(key) == "on" and r.fixture != fid and not r.pinned
                   and not r.context.get("fill"))
        claimed = sum(1 for r in book.records if r.context.get(key) == "on")
        if mine and stray / len(mine) > METER_STRAY:
            out.append(Finding("meter", "problem", f"{name} holds {stray} uses its own meter didn't count", fid,
                               {"uses": len(mine), "unclaimed": stray}))
        if claimed and away / claimed > METER_STRAY:
            out.append(Finding("meter", "problem", f"{away} of the {claimed} uses {name}'s meter counted are elsewhere",
                               fid, {"claimed": claimed, "elsewhere": away}))
        for day, counted in sorted((meter_days or {}).get(key, {}).items()):
            start = dt.datetime.fromisoformat(day).replace(tzinfo=tz).timestamp()
            if start < since or counted < METER_MIN_L:
                continue
            got = sum(r.volume for r in uses[fid] if start <= r.start < start + 86400)
            if not (METER_AGREE[0] <= got / counted <= METER_AGREE[1]):
                out.append(Finding("meter", "problem",
                                   f"{name} has {_gal(got)} on {day}; its meter counted {_gal(counted)}", fid,
                                   {"day": day, "fixture_l": round(got, 1), "meter_l": round(counted, 1)}))

    for fid, fx in kept.items():
        # faucet: nothing faster than a faucet can run
        if fx.kind == "faucet":
            fast = sum(1 for r in uses[fid] if _flow(r) > FAUCET_MAX_LPM and not r.pinned)
            if fast:
                out.append(Finding("faucet", "problem", f"{fx.name} holds {fast} uses faster than a faucet runs", fid,
                                   {"uses": fast}))
        # appliance: none from while it was off
        keys = [k for k, n in book.appliances.items() if n.casefold() == fx.name.casefold()]
        if fx.kind == "appliance" and keys:
            off = sum(1 for r in uses[fid] if not r.pinned and any(r.context.get(k) == "off" for k in keys)
                      and not any(r.context.get(k) == "on" for k in keys)
                      and not any(r.context.get(m) == "on" for m in book.meters))  # (its own meter counted it)
            if off:
                out.append(Finding("appliance", "problem", f"{fx.name} holds {off} uses from while it was off", fid,
                                   {"uses": off}))
        # room: a toilet, shower or bath only where there is one; few flushes in a room with no toilet
        room = book.room_named(fx.name)
        said = book.inventory.get(room) if room else None
        if said is not None and fx.kind in BATHROOM_KINDS and not said.get(fx.kind, 0):
            out.append(Finding("room", "problem", f"{fx.name} is a {fx.kind} in {room}, which has none", fid))
        if said is not None and not said.get("toilet", 0) and fx.kind not in ("toilet", "appliance") and uses[fid]:
            flushes = sum(1 for r in uses[fid] if _flow(r) >= FLUSH_LPM and FLUSH_S[0] <= r.duration <= FLUSH_S[1])
            if flushes >= 5 and flushes / len(uses[fid]) > FLUSH_SHARE:
                out.append(Finding("room", "watch", f"{fx.name} holds {flushes} uses shaped like a flush, and {room} "
                                   "has no toilet", fid, {"uses": len(uses[fid]), "flushes": flushes}))
        # sprawl
        if len(fx.parts) > MAX_PARTS:
            out.append(Finding("sprawl", "watch", f"{fx.name} has grown {len(fx.parts)} shapes", fid,
                               {"parts": len(fx.parts)}))

    # unstable: tonight's regroup moved few uses
    if moved_share is not None and moved_share > UNSTABLE_SHARE:
        out.append(Finding("unstable", "watch", f"Tonight's regroup moved {moved_share:.0%} of the last days' uses",
                           numbers={"moved": round(moved_share, 3)}))
    # unsorted: little water in no kept fixture
    recent = [r for r in book.records if r.start >= since]
    total = sum(r.volume for r in recent)
    loose = sum(r.volume for r in recent if r.fixture not in kept and not r.context.get(REFILL))  # (a leak's: sorted)
    if total > 0 and loose / total > UNSORTED_SHARE:
        out.append(Finding("unsorted", "watch", f"{loose / total:.0%} of the last {DAYS} days' water is in no kept "
                           "fixture", numbers={"share": round(loose / total, 3)}))
    return out
