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
  - refills (0.2.30): the leak check's top-up (engine.leaks, Repeated refills) -- how many alike it takes, how big
    and how long one may be, the longest gap -- only ever sharper (`propose_refills`), from the house's own episodes
    (the alerts it would have given, replayed over the book). A leak check mustn't go deaf: a step is kept only if,
    replayed, it still alerts for every episode it alerts for now, and for at most EXTRA_ALERTS more.
What it never tunes: a person's settings (spots, an appliance's watts, what a room has), and what the checks hold.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise

from .checks import self_check
from .fixtures import Book, _flow
from .hints import FILL, FILL_LPM, FILL_S
from .leaks import LeakSettings, LeakWatch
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


REFILL_KEYS = ("refills", "refills_max_l", "refills_max_s", "refills_gap_s")
REFILL_LIMITS = {"refills": 4, "refills_max_l": 1.0 * GPM, "refills_max_s": 300.0, "refills_gap_s": 3 * 3600.0}
MIN_EPISODES = 3
EXTRA_ALERTS = 1
EDGE = 0.8  # an episode this near a limit (as a share of it) is a reason to widen it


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


def refill_episodes(book: Book, settings: LeakSettings) -> list:
    """The Repeated refills alerts these numbers would have given over the book, replayed use by use."""
    watch = LeakWatch(book, settings)
    out = []
    for rec in sorted(book.records, key=lambda r: r.start):
        watch._expire(rec.start)
        if (alert := watch._refills(rec)) is not None:
            out.append(alert)
    return out


def propose_refills(book: Book, settings: LeakSettings) -> tuple[list[tuple[str, object]], int] | None:
    """Steps toward a sharper refills check, each on its own, from the house's own episodes (only with MIN_EPISODES):
    one top-up fewer to alert (never under REFILL_LIMITS["refills"]); a bigger or longer top-up, or a longer gap, when
    the episodes come near the limit (half again their 95th percentile, twice their gap). Never narrower: one toilet's
    episodes say nothing of another's top-up (on one house the Master's were 0.13 gal, and replayed at 4 top-ups, the
    guest toilet's looked like 0.41-0.45 gal)."""
    episodes = refill_episodes(book, settings)
    if len(episodes) < MIN_EPISODES:
        return None
    by_id = {r.id: r for r in book.records}
    draws = [by_id[u] for a in episodes for u in a.uses if u in by_id]
    gaps = []
    for a in episodes:
        rs = sorted((by_id[u] for u in a.uses if u in by_id), key=lambda r: r.start)
        gaps += [b.start - c.start for c, b in pairwise(rs)]
    lim, steps = REFILL_LIMITS, []
    if settings.refills > lim["refills"]:
        steps.append(("refills", settings.refills - 1))
    for key, values in (("refills_max_l", [r.volume for r in draws]), ("refills_max_s", [r.duration for r in draws])):
        high = _q(values, 0.95)
        if high > EDGE * getattr(settings, key):
            steps.append((key, min(lim[key], high * 1.5)))
    lo, hi = settings.refills_gap_s
    if gaps and max(gaps) > EDGE * hi:
        steps.append(("refills_gap_s", (lo, min(lim["refills_gap_s"], max(gaps) * 2))))
    return [(k, v) for k, v in steps if v != getattr(settings, k)], len(episodes)


def tune_refills(book: Book, settings: LeakSettings) -> list[Tuned]:
    """Each step toward a sharper refills check, replayed over the book: kept if every episode still alerts, and at
    most EXTRA_ALERTS more."""
    proposed = propose_refills(book, settings)
    if proposed is None:
        return []
    steps, n = proposed
    base = refill_episodes(book, settings)
    out = []
    for key, value in steps:
        trial = LeakSettings(**{**{f: getattr(settings, f) for f in settings.__dataclass_fields__}, key: value})
        got = refill_episodes(book, trial)
        lost = [a for a in base if not any(set(a.uses) & set(b.uses) for b in got)]
        extra = [b for b in got if not any(set(a.uses) & set(b.uses) for a in base)]
        kept = not lost and len(extra) <= EXTRA_ALERTS
        why = (("every episode still alerts" + (f", and {len(extra)} more" if extra else "")) if kept else
               "; ".join(x for x in (f"{len(lost)} episode{'s' if len(lost) != 1 else ''} would no longer alert" if lost
                                     else "", f"{len(extra)} more alerts" if len(extra) > EXTRA_ALERTS else "") if x))
        out.append(Tuned(f"refills {key}", getattr(settings, key), value, kept, why,
                         {"episodes": n, "lost": len(lost), "extra": len(extra)}))
    return out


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
