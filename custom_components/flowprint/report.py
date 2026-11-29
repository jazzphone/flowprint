"""What a dashboard draws, as sensor attributes: today by the hour and by fixture, and each fixture's usual, week and
recent uses. In liters, L/min and seconds (the attribute `unit` says so); a dashboard converts. None of it is recorded
(the sensors list it in `_unrecorded_attributes`): it is the moment's picture, not history."""

from __future__ import annotations

import datetime as dt
import statistics
from typing import Any

from homeassistant.util import dt as dt_util

from .core import Flowprint
from .engine.recommend import hot_of

UNIT = {"volume": "L", "flow": "L/min", "time": "s"}
RECENT = 5


def _kept(fp: Flowprint) -> dict[str, Any]:
    return {f.id: f for f in fp.kept()}


def _kind(fp: Flowprint, rec, kept) -> str:
    fx = kept.get(rec.fixture) if rec.fixture else None
    return fx.kind if fx else "other"


def room_of(fp: Flowprint, fid: str) -> str | None:
    """A fixture's room: the room its name starts with, else the room most of its uses are credited to."""
    fx = fp.book.fixtures[fid]
    rooms = {h.room for h in fp.hints.rooms}
    named = [room for room in rooms if fx.name.casefold().startswith(room.casefold() + " ")]
    if named:
        return max(named, key=len)
    shares = fp.book.room_shares(fid)
    return shares[0][0] if shares and shares[0][1] >= 0.5 else None


def today(fp: Flowprint) -> dict[str, Any]:
    """The whole house today: each hour's water by kind, each fixture's, and a usual day."""
    kept = _kept(fp)
    start = fp.today_start()
    records = fp.book.records
    hours: list[dict[str, float]] = [{} for _ in range(24)]
    fixtures: dict[str, dict[str, Any]] = {}
    for r in records:
        if r.start < start:
            continue
        kind = _kind(fp, r, kept)
        hour = dt_util.as_local(dt_util.utc_from_timestamp(r.start)).hour
        hours[hour][kind] = round(hours[hour].get(kind, 0.0) + r.volume, 2)
        key = r.fixture if r.fixture in kept else "other"
        row = fixtures.setdefault(key, {
            "fixture_id": key if key in kept else None,
            "name": kept[key].name if key in kept else "Other",
            "kind": kind, "liters": 0.0, "uses": 0,
        })
        row["liters"] = round(row["liters"] + r.volume, 2)
        row["uses"] += 1
    days: dict[dt.date, float] = {}
    for r in records:
        if r.start < start:
            day = dt_util.as_local(dt_util.utc_from_timestamp(r.start)).date()
            days[day] = days.get(day, 0.0) + r.volume
    full = list(days.values())[1:] if len(days) > 1 else list(days.values())  # the first day kept may be partial
    return {
        "unit": UNIT,
        "hours": hours,
        "fixtures": sorted(fixtures.values(), key=lambda f: -f["liters"]),
        "usual_day_liters": round(statistics.mean(full), 1) if full else None,
    }


def fixture(fp: Flowprint, fid: str | None) -> dict[str, Any]:
    """One fixture (or Other, with None): its kind and room, its usual use, the last 7 days and its recent uses."""
    kept = _kept(fp)
    if fid is None:
        members = [r for r in fp.book.records if r.fixture not in kept]
        kind, room = "other", None
    else:
        members = fp.book.uses_of(fid)
        kind, room = fp.book.fixtures[fid].kind, room_of(fp, fid)
    members.sort(key=lambda r: r.start)
    today_local = dt_util.now().date()
    week = [0.0] * 7
    for r in members:
        age = (today_local - dt_util.as_local(dt_util.utc_from_timestamp(r.start)).date()).days
        if 0 <= age < 7:
            week[6 - age] = round(week[6 - age] + r.volume, 2)
    start = fp.today_start()
    out: dict[str, Any] = {"unit": UNIT, "fixture_id": fid, "kind": kind, "room": room, "week": week,
                           "uses_today": sum(1 for r in members if r.start >= start)}
    if members:
        hot, _ = hot_of(members)
        out["usual"] = {
            "liters": round(statistics.median(r.volume for r in members), 2),
            "duration_s": round(statistics.median(r.duration for r in members)),
            "flow_lpm": round(statistics.median(r.flow for r in members), 2),
            "hot": hot,
        }
        out["recent"] = [
            {"id": r.id, "start": dt_util.utc_from_timestamp(r.start).isoformat(), "duration_s": round(r.duration),
             "liters": round(r.volume, 2)}
            for r in reversed(members[-RECENT:])
        ]
    return out
