"""The power scan: which of a house's power sensors run when a fixture's water does.

A washer or dishwasher fills while its circuit draws power. Given every power sensor's peak in each 5-minute stretch
(Home Assistant keeps that as long-term statistics, cheaply), a sensor is on when its peak is well above its usual
floor. For each fixture, the share of its uses that start while a sensor is on is compared with the house's uses: a
sensor on for most of one fixture's uses, far more than chance, is that fixture's machine.

Only fixtures a machine could be are matched: not a toilet, a shower or a bath. A water heater's power runs with every
shower, and a bedroom's circuit with the toilet its guest uses, but neither is a machine filling with water.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass

from .fixtures import Book

BUCKET_S = 300.0
NEAR_S = 300.0  # a sensor on within this long of a use's start or end counts for it
FLOOR_SHARE = 0.2  # a sensor's floor: the peak it stays under this share of the time
ABOVE_W = 30.0  # on: this many watts over its floor, or half its floor again, whichever is more
MIN_SHARE = 0.6
MIN_Z = 4.0
MIN_USES = 8
NOT_MACHINES = frozenset({"toilet", "shower", "bath"})


@dataclass(slots=True)
class PowerMatch:
    entity_id: str
    fixture_id: str
    share: float  # of the fixture's uses that start while it's on
    base: float  # of the house's uses
    z: float
    on_above: float  # W


def scan(book: Book, peaks: dict[str, list[tuple[float, float]]]) -> list[PowerMatch]:
    """Each power sensor that follows a fixture (its best fixture only), strongest first.

    peaks: entity id -> [(start of a 5-minute stretch, its peak in watts)], oldest first.
    """
    records = book.records
    if not records:
        return []
    by_fixture: dict[str, list] = {}
    for r in records:
        fx = book.fixtures.get(r.fixture) if r.fixture else None
        if fx is not None and fx.kind not in NOT_MACHINES:
            by_fixture.setdefault(r.fixture, []).append(r)
    out = []
    for eid, rows in peaks.items():
        if len(rows) < 12:
            continue
        values = sorted(w for _, w in rows)
        floor = values[int(FLOOR_SHARE * len(values))]
        on_above = floor + max(ABOVE_W, 0.5 * floor)
        starts = [t for t, _ in rows]
        on_at = [w > on_above for _, w in rows]

        def on(r, starts=starts, on_at=on_at) -> bool:
            lo = max(bisect.bisect_right(starts, r.start - NEAR_S - BUCKET_S), 0)
            hi = bisect.bisect_right(starts, r.end + NEAR_S)
            return any(on_at[lo:hi])

        flags = {r.id: on(r) for r in records}
        base = sum(flags.values()) / len(records)
        if not 0 < base < 1:
            continue
        best = None
        for fid, members in by_fixture.items():
            n = len(members)
            if n < MIN_USES:
                continue
            share = sum(flags[r.id] for r in members) / n
            z = (share - base) * n / math.sqrt(n * base * (1 - base))
            if share >= MIN_SHARE and z >= MIN_Z and (best is None or z > best.z):
                best = PowerMatch(eid, fid, share, base, z, round(on_above))
        if best:
            out.append(best)
    out.sort(key=lambda m: -m.z)
    return out
