"""Run Flowprint's engine over a Home Assistant history export and print what it found.

The export is the REST API's history (GET /api/history/period/<start>?filter_entity_id=<sensor>&end_time=<end>
&minimal_response&no_attributes), saved as JSON. Real exports belong in local/, which git ignores.

  python tools/replay.py local/flow.json                     # a summary of every use
  python tools/replay.py local/flow.json --uses --day 2026-11-28  # each use of one day
  python tools/replay.py local/flow.json --fixtures --save local/book.json  # the fixtures it groups
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_path  # noqa: F401
from flowprint_engine import GPM, Book, Reading, Splitter

TO_LPM = {"gal/min": GPM, "L/min": 1.0, "m³/h": 1000 / 60}


def readings(path: Path, unit: str) -> list[Reading]:
    data = json.loads(path.read_text())
    rows = data[0] if data and isinstance(data[0], list) else data
    k = TO_LPM[unit]
    out = []
    for r in rows:
        t = dt.datetime.fromisoformat(r.get("last_changed") or r["last_updated"]).timestamp()
        try:
            out.append(Reading(t, float(r["state"]) * k))
        except ValueError:
            out.append(Reading(t, None))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", type=Path)
    ap.add_argument("--unit", default="gal/min", choices=sorted(TO_LPM))
    ap.add_argument("--tz", default="America/New_York")
    ap.add_argument("--day", help="only this day (YYYY-MM-DD, in --tz)")
    ap.add_argument("--uses", action="store_true", help="print each use")
    ap.add_argument("--fixtures", action="store_true", help="group the uses into fixtures and print them")
    ap.add_argument("--save", type=Path, help="with --fixtures: write the book (fixtures and uses) here as JSON")
    a = ap.parse_args()
    tz = ZoneInfo(a.tz)

    sp, runs = Splitter(), []
    for r in readings(a.export, a.unit):
        if run := sp.feed(r):
            runs.append(run)
    uses = [u for run in runs for u in run.uses]
    if a.day:
        uses = [u for u in uses if dt.datetime.fromtimestamp(u.start, tz).date().isoformat() == a.day]
        runs = [r for r in runs if dt.datetime.fromtimestamp(r.start, tz).date().isoformat() == a.day]

    metered = sum(r.volume for r in runs) / GPM
    found = sum(u.volume for u in uses) / GPM
    days = len({dt.datetime.fromtimestamp(u.start, tz).date() for u in uses}) or 1
    print(f"{len(runs)} runs, {len(uses)} uses over {days} days; {metered:.1f} gal metered, {found:.1f} gal in uses")
    print(f"overlapped {sum(u.overlapped for u in uses)}, adjusted {sum(u.adjusted for u in uses)}, "
          f"small {sum(u.small for u in uses)}, lost runs {sum(r.lost for r in runs)}")

    if a.fixtures:
        return print_fixtures(uses, days, a.save)

    if a.uses:
        print(f"\n{'start':>8} {'secs':>5} {'gal/min':>7} {'peak':>5} {'gal':>6}  notes")
        for u in uses:
            notes = " ".join(n for n, on in (("overlap", u.overlapped), ("adjusted", u.adjusted), ("small", u.small)) if on)
            print(f"{dt.datetime.fromtimestamp(u.start, tz):%H:%M:%S} {u.duration:5.0f} {u.flow / GPM:7.2f} "
                  f"{u.peak / GPM:5.2f} {u.volume / GPM:6.2f}  {notes}")
        return 0

    # Uses by flow and duration: where fixtures will show up as clusters.
    flows = [0.1, 0.25, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 99]
    secs = [10, 30, 60, 120, 300, 600, 1200, 99999]
    grid: Counter = Counter()
    for u in uses:
        f = next(i for i, b in enumerate(flows) if u.flow / GPM < b)
        s = next(i for i, b in enumerate(secs) if u.duration < b)
        grid[f, s] += 1
    heads = ["<10s", "<30s", "<1m", "<2m", "<5m", "<10m", "<20m", "20m+"]
    print(f"\n{'gal/min':>10} " + " ".join(f"{h:>6}" for h in heads))
    lo = 0.0
    for i, b in enumerate(flows):
        label = f"{lo:g}-{b:g}" if b < 99 else f"{lo:g}+"
        print(f"{label:>10} " + " ".join(f"{grid[i, j] or '':>6}" for j in range(len(secs))))
        lo = b
    return 0


def print_fixtures(uses, days: int, save: Path | None) -> int:
    book = Book()
    for u in sorted(uses, key=lambda u: u.start):
        book.add(u)
    book.regroup()
    if save:
        save.write_text(json.dumps(book.to_dict()))
    total = sum(r.volume for r in book.records) or 1.0

    def med(v):
        v = sorted(v)
        return v[len(v) // 2] if v else 0.0

    rows = []
    for f in book.fixtures.values():
        rs = book.uses_of(f.id)
        rows.append((sum(r.volume for r in rs), f, rs))
    rows.sort(key=lambda row: -row[0])
    print(f"\n{'fixture':<14} {'uses':>5} {'a day':>6} {'gal/min':>7} {'secs':>6} {'gal':>6} {'all gal':>8} {'share':>6}")
    for vol, f, rs in rows:
        print(f"{f.name:<14} {len(rs):5} {len(rs) / days:6.1f} {med(r.flow for r in rs) / GPM:7.2f} "
              f"{med(r.duration for r in rs):6.0f} {med(r.volume for r in rs) / GPM:6.2f} {vol / GPM:8.1f} "
              f"{vol / total:6.1%}")
    left = book.unsorted()
    print(f"{'(unsorted)':<14} {len(left):5} {len(left) / days:6.1f} {'':>7} {'':>6} {'':>6} "
          f"{sum(r.volume for r in left) / GPM:8.1f} {sum(r.volume for r in left) / total:6.1%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
