"""Hints: what other sensors say was going on when a use started.

A use's shape can't tell two identical toilets apart, or an appliance's fill from a faucet. Other sensors can:

- **Rooms.** Motion, occupancy, door and light entities, each in a room. A use's room is the room most recently active
  when it started: the one whose activity began latest within ACTIVE_S before the start (or just after it).
- **Appliances.** An entity that says an appliance is running: a running binary sensor, a machine state, or a power
  sensor above a threshold. A use records each appliance as on or off.

The context is a small dict kept with each use: the room most recently active ("room"), every room active around the
start ("rooms", comma-separated, for learning which rooms a fixture is in), and each appliance on or off:
{"room": "Hall Bath", "rooms": "Hall Bath,Kitchen", "binary_sensor.washer_running": "on"}.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

ROOM = "room"
ROOMS = "rooms"
# A room's activity counts for a use when it began this long before the start (s), or up to AFTER_S after it.
ACTIVE_S = 600.0
AFTER_S = 30.0
# A room is active for a use when its activity began this long before the start (s): motion sensors turn on again
# while someone moves about, so a person in the room keeps it active.
RECENT_S = 300.0
# States that mean off, idle or nothing, whatever the entity.
OFF_STATES = frozenset(
    {"off", "idle", "standby", "stop", "stopped", "none", "unknown", "unavailable", "", "closed", "clear", "not_home",
     "false", "0", "ready", "finished", "end", "pause", "paused", "docked"}
)


@dataclass(frozen=True, slots=True)
class RoomHint:
    entity_id: str
    room: str


@dataclass(frozen=True, slots=True)
class ApplianceHint:
    entity_id: str
    name: str
    on_above: float | None = None  # a numeric sensor (power, W) is on above this
    # On when it was on at any time this close to the start (s): a machine filling with water may draw little power
    # for a few minutes between its heating and its pumping.
    within_s: float = 0.0


def is_on(state: str | None, on_above: float | None = None) -> bool:
    if state is None:
        return False
    if on_above is not None:
        try:
            return float(state) > on_above
        except ValueError:
            return False
    return state.strip().lower() not in OFF_STATES


@dataclass(slots=True)
class Timeline:
    """One entity's states over time, oldest first."""

    times: list[float] = field(default_factory=list)
    states: list[str] = field(default_factory=list)

    def add(self, t: float, state: str) -> None:
        if self.times and t < self.times[-1]:
            i = bisect.bisect_right(self.times, t)
            self.times.insert(i, t)
            self.states.insert(i, state)
            return
        if self.states and self.states[-1] == state:
            return
        self.times.append(t)
        self.states.append(state)

    def state_at(self, t: float) -> str | None:
        i = bisect.bisect_right(self.times, t) - 1
        return self.states[i] if i >= 0 else None

    def last_onset(self, t: float, on_above: float | None = None) -> float | None:
        """When it last turned on at or before t (None if it never did in what is kept)."""
        i = bisect.bisect_right(self.times, t) - 1
        while i >= 0:
            if is_on(self.states[i], on_above) and (i == 0 or not is_on(self.states[i - 1], on_above)):
                return self.times[i]
            i -= 1
        return None

    def on_within(self, t: float, within: float, on_above: float | None = None) -> bool:
        """On at any time from t - within to t + within."""
        if is_on(self.state_at(t - within), on_above):
            return True
        lo = bisect.bisect_right(self.times, t - within)
        hi = bisect.bisect_right(self.times, t + within)
        return any(is_on(st, on_above) for st in self.states[lo:hi])

    def prune(self, before: float) -> None:
        """Forget states older than before, keeping the one in force then."""
        i = bisect.bisect_right(self.times, before) - 1
        if i > 0:
            del self.times[:i]
            del self.states[:i]


@dataclass(slots=True)
class Hints:
    """The hint sensors a house has, and the context they give a use."""

    rooms: list[RoomHint] = field(default_factory=list)
    appliances: list[ApplianceHint] = field(default_factory=list)

    @property
    def entity_ids(self) -> list[str]:
        return [h.entity_id for h in self.rooms] + [h.entity_id for h in self.appliances]

    def context(self, t: float, timelines: dict[str, Timeline]) -> dict[str, str]:
        out: dict[str, str] = {}
        room = self.room_at(t, timelines)
        if room:
            out[ROOM] = room
        active = self.active_rooms(t, timelines)
        if active:
            out[ROOMS] = ",".join(sorted(active))
        for h in self.appliances:
            tl = timelines.get(h.entity_id)
            out[h.entity_id] = "on" if tl and tl.on_within(t, h.within_s, h.on_above) else "off"
        return out

    def active_rooms(self, t: float, timelines: dict[str, Timeline]) -> set[str]:
        """Every room that turned active within RECENT_S before t (or AFTER_S after). A light left on, or someone
        sitting still for longer, doesn't count: in a busy house that would be most rooms most of the time."""
        out = set()
        for h in self.rooms:
            tl = timelines.get(h.entity_id)
            if tl is None or h.room in out:
                continue
            onset = tl.last_onset(t + AFTER_S)
            if onset is not None and onset >= t - RECENT_S:
                out.add(h.room)
        return out

    def room_at(self, t: float, timelines: dict[str, Timeline]) -> str | None:
        """The room whose activity began latest before t, within ACTIVE_S.

        Failing that, a room that turns active just after t (within AFTER_S); failing that, a room active all along
        (a light left on for hours).
        """
        best, best_rank = None, -math.inf
        for h in self.rooms:
            tl = timelines.get(h.entity_id)
            if tl is None:
                continue
            onset = tl.last_onset(t + AFTER_S)
            if onset is None:
                continue
            if t - ACTIVE_S <= onset <= t:
                rank = onset
            elif onset > t:
                rank = t - ACTIVE_S - 1
            elif is_on(tl.state_at(t)):
                rank = t - ACTIVE_S - 2
            else:
                continue
            if rank > best_rank:
                best, best_rank = h.room, rank
        return best

    def to_dict(self) -> dict:
        return {
            "rooms": [{"entity_id": h.entity_id, "room": h.room} for h in self.rooms],
            "appliances": [
                {"entity_id": h.entity_id, "name": h.name, "on_above": h.on_above, "within_s": h.within_s}
                for h in self.appliances
            ],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Hints:
        return cls(
            rooms=[RoomHint(r["entity_id"], r["room"]) for r in data.get("rooms", [])],
            appliances=[
                ApplianceHint(a["entity_id"], a["name"], a.get("on_above"), a.get("within_s", 0.0))
                for a in data.get("appliances", [])
            ],
        )
