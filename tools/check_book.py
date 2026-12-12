"""Run Flowprint's self-check on a house's own book, kept on disk: what every change must keep true there.

A house's book is its Home Assistant store file (.storage/flowprint.<entry id>), copied with its options and its
appliances' meter history into a folder under local/ (git ignores it: a house's water is its own):

  local/house/flowprint.json   the store file
  local/house/options.json     {"options": <the config entry's options>, "time_zone": "America/New_York"}
  local/house/meter.json       the REST history of each appliance meter (GET /api/history/period/...), optional

  python tools/check_book.py local/house          # regroup with today's code, every check (exit 1 on a problem),
                                                  # and what tonight's tuning would try and keep

tests/test_house_replay.py runs it on every folder under local/ that has one, so the suite holds each house you keep
to it; on a machine without one (GitHub's), it skips.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_path  # noqa: F401
from flowprint_engine import Book
from flowprint_engine.checks import DAYS, moved_share, self_check
from flowprint_engine.hints import METER_UNITS, Timeline, meter_claims


def load(folder: Path) -> tuple[Book, dict, str]:
    store = json.loads((folder / "flowprint.json").read_text())["data"]
    conf = json.loads((folder / "options.json").read_text())
    opts, tz = conf["options"], conf.get("time_zone", "UTC")
    book = Book.from_dict(store["book"], keep_days=3650)
    book.inventory = dict(opts.get("inventory") or {})
    meters = [m["entity_id"] for m in (store.get("hints") or {}).get("meters", [])]
    book.meters = set(meters)
    book.humid_rooms = {h["room"] for h in (store.get("hints") or {}).get("humidity", [])}
    book.spot_fixtures = {sp["spot"]: sp["fixture"] for sp in opts.get("spots", []) if sp.get("fixture")}
    book.appliances = {a["entity_id"]: a.get("name") or a["entity_id"] for a in opts.get("appliances", [])}
    days = dict(store.get("meter_days") or {})
    if (folder / "meter.json").exists():  # (the meters' own history, when kept: their days counted, their uses claimed
        # again, as Flowprint rereads them)
        units = {m["entity_id"]: m.get("to_liters", 1.0) for m in (store.get("hints") or {}).get("meters", [])}
        for line in json.loads((folder / "meter.json").read_text()):
            eid = line[0]["entity_id"]
            k = units.get(eid, METER_UNITS["gal"])
            timeline = Timeline()
            for s in line:
                timeline.add(dt.datetime.fromisoformat(s["last_changed"]).timestamp(), s["state"])
            for r in book.records:
                if r.context.get(eid) == "on":
                    del r.context[eid]
            book.claimed(eid, meter_claims(book.records, timeline, k, book.not_claimable))
            counted: dict[str, float] = {}
            prev = None
            for s in line:
                try:
                    v = float(s["state"])
                except (TypeError, ValueError):
                    continue
                if prev is not None and v > prev:
                    when = dt.datetime.fromisoformat(s["last_changed"]).astimezone(ZoneInfo(tz))
                    counted[when.date().isoformat()] = counted.get(when.date().isoformat(), 0.0) + (v - prev) * k
                prev = v
            days[eid] = counted
    return book, days, tz


def check(folder: Path) -> list:
    book, days, tz = load(folder)
    end = max(r.end for r in book.records)
    recent = {r.id: r.fixture for r in book.records if r.start >= end - DAYS * 86400}
    book.regroup()
    moved = moved_share(book, recent)
    book.regroup()  # (a second night: what the first settled stays settled)
    return self_check(book, end, meter_days=days, moved_share=moved, timezone=tz)


def tuned(folder: Path) -> list:
    """What tonight's tuning would try on the house, and keep (engine.tune)."""
    from flowprint_engine.tune import tune

    book, days, tz = load(folder)
    store = json.loads((folder / "flowprint.json").read_text())["data"]
    profiles = {k: (tuple(v[0]), tuple(v[1])) for k, v in ((store.get("tuning") or {}).get("fills") or {}).items()}
    book.regroup()
    from flowprint_engine import LeakSettings
    from flowprint_engine.tune import tune_refills

    settings = LeakSettings(timezone=tz)
    for key, value in ((store.get("tuning") or {}).get("refills") or {}).items():
        setattr(settings, key, tuple(value) if isinstance(value, list) else value)
    return tune(book, profiles, max(r.end for r in book.records), meter_days=days, timezone=tz) + \
        tune_refills(book, settings)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    folder = ap.parse_args().folder
    found = check(folder)
    for f in found:
        print(f"[{f.severity}] {f.check}: {f.text}")
    if not found:
        print("OK: every check holds")
    for t in tuned(folder):
        print(f"tune {t.what}: {t.before} -> {t.after}: {'kept' if t.kept else 'not kept'} ({t.why})")
    return 1 if any(f.severity == "problem" for f in found) else 0


if __name__ == "__main__":
    sys.exit(main())
