"""Flowprint tunes its own numbers, within its checks.

Some of Flowprint's numbers were set from one house's measurements (an appliance's fill: 0.35-1.0 gal/min for
30-150 s, from one dishwasher). Each night, after its self-check, it proposes those numbers again from the house's own
uses, inside LIMITS it can never leave; tries each proposal on a copy of the book (regrouped); and keeps it only if no
check (engine.checks) is worse there than it is now. What it kept, and when, is on the Health sensor; a kept change
followed by a new problem the next night is put back (core).

What it tunes:
  - fills: each appliance's own fill shape (flow and length), from its fills (FILL) -- the 5th to 95th percentile,
    a FILL_MARGIN wider, within FILL_LIMITS, once it has MIN_FILLS. A narrower shape takes fills that ran unlike its
    own away from it (on the copy: their FILL dropped); a wider one lets new uses in from then on.
What it never tunes: a person's settings (spots, an appliance's watts, what a room has), and what the checks hold.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .checks import self_check
from .fixtures import Book, _flow
from .hints import FILL, FILL_LPM, FILL_S
from .units import GPM

FILL_LIMITS = ((0.2 * GPM, 1.6 * GPM), (15.0, 300.0))  # never outside: (L/min), (s)
FILL_MARGIN = 1.2  # the 5th-95th percentile, this much wider each way
MIN_FILLS = 10
CHANGE = 0.05  # a proposal this close to what is (each end, as a share) isn't worth trying

Profile = tuple[tuple[float, float], tuple[float, float]]


@dataclass(slots=True)
class Tuned:
    """One proposal and what came of it."""

    what: str  # "fills sensor.dishwasher_power"
    before: Profile
    after: Profile
    kept: bool
    why: str
    numbers: dict = field(default_factory=dict)


def _q(values: list[float], q: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, max(0, round(q * (len(values) - 1))))]


def _clamp(lo: float, hi: float, limits: tuple[float, float]) -> tuple[float, float]:
    return max(limits[0], min(lo, limits[1])), min(limits[1], max(hi, limits[0]))


def propose_fills(book: Book) -> dict[str, tuple[Profile, int]]:
    """Each appliance's fill shape from its own fills, and how many there were (only those with MIN_FILLS)."""
    out = {}
    for key, name in book.appliances.items():
        fid = next((f.id for f in book.fixtures.values() if f.confirmed and f.kind == "appliance"
                    and f.name.casefold() == name.casefold()), None)
        fills = [r for r in book.records if r.fixture == fid and key in (r.context.get(FILL) or "").split(",")]
        if fid is None or len(fills) < MIN_FILLS:
            continue
        flows = [_flow(r) for r in fills]
        secs = [r.duration for r in fills]
        flow = _clamp(_q(flows, 0.05) / FILL_MARGIN, _q(flows, 0.95) * FILL_MARGIN, FILL_LIMITS[0])
        length = _clamp(_q(secs, 0.05) / FILL_MARGIN, _q(secs, 0.95) * FILL_MARGIN, FILL_LIMITS[1])
        out[key] = ((flow, length), len(fills))
    return out


def _changed(a: Profile, b: Profile) -> bool:
    return any(abs(x - y) > CHANGE * max(abs(x), 1e-9) for pa, pb in zip(a, b, strict=True)
               for x, y in zip(pa, pb, strict=True))


def _copy(book: Book) -> Book:
    out = Book.from_dict(book.to_dict(), keep_days=book.keep_days)
    out.inventory, out.meters = dict(book.inventory), set(book.meters)
    out.spot_fixtures, out.appliances = dict(book.spot_fixtures), dict(book.appliances)
    return out


def _problems(book: Book, now: float, meter_days, timezone: str) -> set[tuple[str, str]]:
    return {(f.check, f.text) for f in self_check(book, now, meter_days=meter_days, timezone=timezone)
            if f.severity == "problem"}


def tune(book: Book, profiles: dict[str, Profile], now: float, *, meter_days=None,
         timezone: str = "UTC") -> list[Tuned]:
    """Each proposal, tried on a copy of the book: kept if no check is worse there than now."""
    out = []
    base = None
    for key, (cand, n) in propose_fills(book).items():
        cur = profiles.get(key, (FILL_LPM, FILL_S))
        if not _changed(cur, cand):
            continue
        if base is None:
            base = _problems(book, now, meter_days, timezone)
        trial = _copy(book)
        (flo, fhi), (slo, shi) = cand
        dropped = 0
        for r in trial.records:  # (a fill unlike its own shape now isn't one)
            keys = (r.context.get(FILL) or "").split(",")
            if key in keys and not (flo <= _flow(r) <= fhi and slo <= r.duration <= shi):
                rest = [k for k in keys if k and k != key]
                if rest:
                    r.context[FILL] = ",".join(rest)
                else:
                    r.context.pop(FILL, None)
                dropped += 1
        trial.regroup()
        worse = _problems(trial, now, meter_days, timezone) - base
        out.append(Tuned(f"fills {key}", cur, cand, not worse,
                         "no check worse" if not worse else "; ".join(sorted(t for _, t in worse)),
                         {"fills": n, "no_longer_fills": dropped}))
    return out
