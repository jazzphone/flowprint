"""Split a house's flow history two ways, the splitter at a git ref (old) and the working tree's (new), and compare.

Each run is split both ways; each use is placed against a copy of the house's book (its fixtures as they are, nothing
regrouped), with the hints its book kept for that moment. Per day it prints how many uses each gives and the water
per fixture; then every run they split differently. House data stays in local/, which git ignores:

  local/split-replay/flow-*.json   the flow sensor's REST history (GET /api/history/period/...&minimal_response
                                   &no_attributes), one or more exports; overlaps are read once
  local/split-replay/store.json    the house's store file (.storage/flowprint.<entry id>), a copy
  local/split-replay/options.json  {"options": <the config entry's options>, "time_zone": "America/New_York"}
  local/split-replay/truth.json    optional: what happened in runs a person could tell ({"cases": [{"run":
                                   "2026-12-02 18:48:37", "why": ..., "uses": [["18:48:37", "19:12:18", 80, 1.4],
                                   ...]}]}, each use its start, its end, how far off the end may be (s) and its
                                   gal/min; "set" groups them,
                                   e.g. the ones the costs were fitted on and the ones kept back to check them); each
                                   way is scored on them

  python tools/split_replay.py local/split-replay                  # old = HEAD
  python tools/split_replay.py local/split-replay --old v0.2.34 --runs --json local/split-replay/out.json

A meter's start-up zero (a 0 straight from a flow, water again within BLIP_S) is dropped, as Home Assistant's catch-up
drops it; `unavailable` is a gap, as the splitter reads it live.
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import importlib.util
import json
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_path  # noqa: F401
from flowprint_engine import GPM, Book, Reading
from flowprint_engine.fixtures import Record
from flowprint_engine.hints import AFTER, FILL, REFILL

ROOT = Path(__file__).resolve().parents[1]
ENGINE = "custom_components/flowprint/engine"
BLIP_S = 15.0  # the integration's const.BLIP_S
SAME_S = 2.0  # a use starting this close to one the book kept takes its hints
NEAR_S = 600.0  # else the hints of the book's use it starts inside, or the nearest this close
LAYER_S, LAYER_LPM = 300.0, 0.6 * GPM  # a layer: at least this long, under this flow
TRUTH_START_S = 20.0
TRUTH_FLOW = 0.25  # a told use's flow, within this share


def old_engine(ref: str):
    """The engine as it was at a git ref, loaded as its own package beside today's."""
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", ref, ENGINE], capture_output=True, check=True).stdout
    where = Path(tempfile.mkdtemp(prefix="flowprint-old-"))
    with tarfile.open(fileobj=BytesIO(tar)) as t:
        t.extractall(where, filter="data")
    folder = where / ENGINE
    spec = importlib.util.spec_from_file_location("flowprint_engine_old", folder / "__init__.py",
                                                  submodule_search_locations=[str(folder)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["flowprint_engine_old"] = module
    spec.loader.exec_module(module)
    return module


def readings(folder: Path) -> tuple[list[Reading], int]:
    """Every export's readings in time order, each moment once, and the start-up zeros dropped (how many)."""
    seen: dict[float, float | None] = {}
    for path in sorted(folder.glob("flow-*.json")):
        data = json.loads(path.read_text())
        for r in data[0] if data and isinstance(data[0], list) else data:
            t = dt.datetime.fromisoformat(r.get("last_changed") or r["last_updated"]).timestamp()
            try:
                seen[t] = float(r["state"]) * GPM
            except ValueError:
                seen[t] = None
    out = [Reading(t, seen[t]) for t in sorted(seen)]
    keep, dropped = [], 0
    for i, r in enumerate(out):
        prev = next((p.flow for p in reversed(out[max(0, i - 3):i]) if p.flow is not None), 0.0)
        nxt = out[i + 1] if i + 1 < len(out) else None
        if (r.flow == 0 and prev > 0.35 and nxt is not None and nxt.flow and nxt.t - r.t <= BLIP_S):
            dropped += 1
            continue
        keep.append(r)
    return keep, dropped


def load_book(folder: Path) -> tuple[Book, str]:
    store = json.loads((folder / "store.json").read_text())["data"]
    conf = json.loads((folder / "options.json").read_text())
    opts = conf["options"]
    book = Book.from_dict(store["book"], keep_days=3650)
    book.inventory = dict(opts.get("inventory") or {})
    book.meters = {m["entity_id"] for m in (store.get("hints") or {}).get("meters", [])}
    book.humid_rooms = {h["room"] for h in (store.get("hints") or {}).get("humidity", [])}
    book.spot_fixtures = {sp["spot"]: sp["fixture"] for sp in opts.get("spots", []) if sp.get("fixture")}
    book.appliances = {a["entity_id"]: a.get("name") or a["entity_id"] for a in opts.get("appliances", [])}
    return book, conf.get("time_zone", "UTC")


class Placer:
    """Places uses against the book as it is: its fixtures and their uses' hints, worked out once."""

    def __init__(self, book: Book) -> None:
        self.book = book
        self.fixtures = [f for f in book.fixtures.values()]
        self.profiles = book._profiles(self.fixtures)
        self.recs = sorted(book.records, key=lambda r: r.start)
        self.starts = [r.start for r in self.recs]

    def context(self, start: float) -> dict[str, str]:
        i = bisect.bisect_left(self.starts, start - SAME_S)
        if i < len(self.recs) and abs(self.recs[i].start - start) <= SAME_S:
            return dict(self.recs[i].context)
        j = bisect.bisect_right(self.starts, start) - 1
        around = [r for r in self.recs[max(0, j - 3):j + 1] if r.start <= start <= r.end]
        if around:
            ctx = dict(around[-1].context)
        else:
            near = [r for r in self.recs[max(0, j):j + 2] if abs(r.start - start) <= NEAR_S]
            ctx = dict(min(near, key=lambda r: abs(r.start - start)).context) if near else {}
        # (borrowed from another use: what was that use's alone -- its meter's claim, a fill, a top-up, a flush
        # before it -- is not this one's)
        for k in (AFTER, FILL, REFILL, *self.book.meters):
            ctx.pop(k, None)
        return ctx

    def place(self, u) -> str | None:
        rec = Record(id="replay", start=u.start, end=u.end, flow=u.flow, peak=u.peak, volume=u.volume, small=u.small,
                     overlapped=u.overlapped, adjusted=u.adjusted, context=self.context(u.start))
        return self.book._place(rec, self.fixtures, self.profiles)


def split_all(engine, rs: list[Reading], shapes=None) -> tuple[list, float]:
    sp = engine.Splitter(shapes=shapes) if shapes is not None else engine.Splitter()
    t0, runs = time.perf_counter(), []
    for r in rs:
        if run := sp.feed(r):
            runs.append(run)
    return runs, time.perf_counter() - t0


def layers(runs) -> int:
    """Long, low uses that ride under others nearly all their length: a fixture turned up, split into a layer."""
    n = 0
    for run in runs:
        for u in run.uses:
            if u.duration < LAYER_S or u.flow >= LAYER_LPM:
                continue
            spans = sorted((max(u.start, v.start), min(u.end, v.end)) for v in run.uses if v is not u
                           and v.start < u.end and v.end > u.start)
            under, reach = 0.0, u.start
            for a, b in spans:  # (the time another use ran beside it, overlaps counted once)
                under += max(0.0, b - max(a, reach))
                reach = max(reach, b)
            n += under >= 0.8 * u.duration
    return n


def truth_score(runs, cases: list[dict], tz) -> tuple[int, int, list[str]]:
    """How many of the uses a person could tell each way found (start within TRUTH_START_S, end within the use's own
    tolerance, flow within TRUTH_FLOW), of how many; and the runs where it missed one."""
    by_start = {dt.datetime.fromtimestamp(r.start, tz).strftime("%Y-%m-%d %H:%M:%S"): r for r in runs}
    found = total = 0
    missed = []
    for case in cases:
        run = by_start.get(case["run"])
        day = case["run"][:10]
        for start, end, tol, gpm in case["uses"]:
            total += 1
            s = dt.datetime.fromisoformat(f"{day}T{start}").replace(tzinfo=tz).timestamp()
            e = dt.datetime.fromisoformat(f"{day}T{end}").replace(tzinfo=tz).timestamp()
            if e < s:
                e += 86400
            if run and any(abs(u.start - s) <= TRUTH_START_S and abs(u.end - e) <= tol
                           and abs(u.flow / GPM - gpm) <= TRUTH_FLOW * gpm for u in run.uses):
                found += 1
            elif case["run"] not in missed:
                missed.append(case["run"])
    return found, total, missed


def differ(a, b) -> bool:
    if len(a.uses) != len(b.uses):
        return True
    for u, v in zip(sorted(a.uses, key=lambda u: u.start), sorted(b.uses, key=lambda u: u.start), strict=True):
        if abs(u.start - v.start) > 1 or abs(u.end - v.end) > 1 or abs(u.volume - v.volume) > 0.05 * GPM:
            return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--old", default="HEAD", help="the git ref of the old splitter (default HEAD)")
    ap.add_argument("--runs", action="store_true", help="print every run split differently, use by use")
    ap.add_argument("--day", help="only this day (YYYY-MM-DD)")
    ap.add_argument("--json", type=Path, help="write the comparison here as JSON")
    a = ap.parse_args()

    book, tz_name = load_book(a.folder)
    tz = ZoneInfo(tz_name)
    rs, dropped = readings(a.folder)
    old = old_engine(a.old)
    import flowprint_engine as new

    placer = Placer(book)
    shapes = book.shape_cost if hasattr(book, "shape_cost") else None
    old_runs, old_s = split_all(old, rs)
    new_runs, new_s = split_all(new, rs, shapes)
    print(f"{len(rs)} readings ({dropped} start-up zeros dropped); old {len(old_runs)} runs in {old_s:.1f} s, "
          f"new {len(new_runs)} runs in {new_s:.1f} s")
    print(f"layers: old {layers(old_runs)}, new {layers(new_runs)}")
    truth = {}
    if (a.folder / "truth.json").exists():
        cases = json.loads((a.folder / "truth.json").read_text())["cases"]
        for side, runs in (("old", old_runs), ("new", new_runs)):
            found, total, missed = truth_score(runs, cases, tz)
            truth[side] = {"found": found, "total": total, "missed": missed}
            print(f"told uses found: {side} {found} of {total}; missed in {', '.join(missed) or 'none'}")
            for name in sorted({c.get("set") for c in cases if c.get("set")}):
                f, t, _ = truth_score(runs, [c for c in cases if c.get("set") == name], tz)
                print(f"  ({name}: {f} of {t})")
    by_start = {round(r.start): r for r in old_runs}
    pairs = [(by_start.get(round(r.start)), r) for r in new_runs]
    assert all(o is not None for o, _ in pairs), "the runs themselves differ"
    name = {f.id: f.name for f in book.fixtures.values()}

    def day_of(t):
        return dt.datetime.fromtimestamp(t, tz).date().isoformat()

    def hm(t):
        return dt.datetime.fromtimestamp(t, tz).strftime("%H:%M:%S")

    def uses_of(run):
        out = []
        for u in sorted(run.uses, key=lambda u: u.start):
            fid = placer.place(u)
            out.append({"start": hm(u.start), "secs": round(u.duration), "gpm": round(u.flow / GPM, 2),
                        "gal": round(u.volume / GPM, 2), "fixture": name.get(fid, "(unsorted)"),
                        "adjusted": u.adjusted, "overlapped": u.overlapped, "small": u.small})
        return out

    days: dict[str, dict] = defaultdict(lambda: {"runs": 0, "differ": 0, "old_uses": 0, "new_uses": 0,
                                                 "gal": 0.0, "old": Counter(), "new": Counter()})
    diffs = []
    for o, n in pairs:
        d = day_of(n.start)
        if a.day and d != a.day:
            continue
        row = days[d]
        row["runs"] += 1
        row["gal"] += n.volume / GPM
        ou, nu = uses_of(o), uses_of(n)
        row["old_uses"] += len(ou)
        row["new_uses"] += len(nu)
        for u in ou:
            row["old"][u["fixture"]] += u["gal"]
        for u in nu:
            row["new"][u["fixture"]] += u["gal"]
        if differ(o, n):
            row["differ"] += 1
            diffs.append({"day": d, "start": hm(n.start), "end": hm(n.end), "gal": round(n.volume / GPM, 2),
                          "old": ou, "new": nu})

    print(f"\n{'day':<10} {'runs':>5} {'differ':>6} {'gal':>7} {'uses old':>8} {'new':>5}")
    for d in sorted(days):
        r = days[d]
        print(f"{d:<10} {r['runs']:5} {r['differ']:6} {r['gal']:7.1f} {r['old_uses']:8} {r['new_uses']:5}")
    tot_old, tot_new = Counter(), Counter()
    for r in days.values():
        tot_old.update(r["old"])
        tot_new.update(r["new"])
    print(f"\n{'fixture (all days)':<32} {'old gal':>8} {'new gal':>8} {'change':>7}")
    for f in sorted(set(tot_old) | set(tot_new), key=lambda f: -max(tot_old[f], tot_new[f])):
        print(f"{f:<32} {tot_old[f]:8.1f} {tot_new[f]:8.1f} {tot_new[f] - tot_old[f]:+7.1f}")
    print(f"\n{len(diffs)} runs split differently")
    if a.runs:
        for x in diffs:
            print(f"\n{x['day']} {x['start']}-{x['end']}  {x['gal']} gal")
            for side in ("old", "new"):
                for u in x[side]:
                    flags = "".join(c for c, on in (("a", u["adjusted"]), ("o", u["overlapped"]), ("s", u["small"]))
                                    if on)
                    print(f"  {side:<3} {u['start']} {u['secs']:5}s {u['gpm']:5.2f} gpm {u['gal']:6.2f} gal  "
                          f"{flags:<3} {u['fixture']}")
    if a.json:
        a.json.write_text(json.dumps({
            "days": {d: {**{k: v for k, v in r.items() if k not in ("old", "new")},
                         "old": dict(r["old"]), "new": dict(r["new"])} for d, r in sorted(days.items())},
            "fixtures": {f: [round(tot_old[f], 2), round(tot_new[f], 2)] for f in set(tot_old) | set(tot_new)},
            "diffs": diffs, "old_s": old_s, "new_s": new_s, "truth": truth,
            "layers": {"old": layers(old_runs), "new": layers(new_runs)}}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
