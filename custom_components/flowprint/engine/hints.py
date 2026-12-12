"""Hints: what other sensors say was going on when a use started.

A use's shape can't tell two identical toilets apart, or an appliance's fill from a faucet. Other sensors can:

- **Rooms.** Motion, occupancy, door and light entities, each in a room. A short use's room is the room someone left
  just after it: of the rooms whose motion or occupancy began within LEFT_BEGAN_S before the start and stopped
  within STOP_S after the end, the one that stopped first. People leave a bathroom soon after washing their hands,
  while a busy kitchen goes on. Failing that (and for a long use), the room whose activity began latest within
  ACTIVE_S before the start (or just after it). (On one house, 2026-11-29, hands washed just after a flush: 16 of 42
  in the flush's room this way, 14 by the latest start alone. Most were missed because a ceiling motion sensor
  doesn't see someone standing still at a sink: theirs had gone off before the washing ended.)
- **Humidity.** A bathroom's humidity sensor rises for a shower or a bath, there and nowhere else. It's known only
  HUMID_S after the start, so it's added to the use then, with the hot water.
- **Appliances.** An entity that says an appliance is running: a running binary sensor, a machine state, or a power
  sensor above a threshold. A use records each appliance as on or off.
- **Hot water.** A tank water heater's temperature (its lower tank, where cold water comes in, shows it best) drops
  while hot water is drawn. A use's drop per liter says it was hot, warm or cold: a shower is hot, a flush cold.
  It's known only HOT_LAG_S after the use ends, so it's added to the use then.

The context is a small dict kept with each use: the room most recently active ("room"), every room active around the
start ("rooms", comma-separated, for learning which rooms a fixture is in), and each appliance on or off:
{"room": "Hall Bath", "rooms": "Hall Bath,Kitchen", "binary_sensor.washer_running": "on"}. Later, also "humid" (the
rooms whose humidity rose).
"""

from __future__ import annotations

import bisect
import datetime as dt
import math
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

ROOM = "room"
ROOMS = "rooms"
FANS = "fans"  # the rooms whose exhaust fan ran around the start, comma-separated
HUMID = "humid"  # the rooms whose humidity rose after the start (a shower's or a bath's), comma-separated
AFTER = "after"  # the room of a kept toilet flushed just before (or while) this use started: hands washed after
HOT = "hot"  # "hot", "warm" or "cold"
HOT_RATE = "hot_rate"  # the tank's drop, °C per liter, as text
# The tank's drop is read from the use's start to this long after its end (s): the tank's sensor reports slowly.
HOT_LAG_S = 600.0
# °C of drop per liter: under COLD_BELOW a use drew no hot water to speak of (about 0.3 °F a gallon in a 50 gallon
# tank), at HOT_FROM or more it drew mostly hot (about 1 °F a gallon).
COLD_BELOW = 0.044
HOT_FROM = 0.147
# A room's activity counts for a use when it began this long before the start (s), or up to AFTER_S after it.
ACTIVE_S = 600.0
AFTER_S = 30.0
# A room is active for a use when its activity began this long before the start (s): motion sensors turn on again
# while someone moves about, so a person in the room keeps it active.
RECENT_S = 300.0
# SPOTS (0.2.18): a place in a room where one fixture is (the kitchen sink), and the sensors that say someone is
# there: a camera's zone, or a radar's distance within so far. SPOTS lists the spots someone was at from SPOT_BEFORE_S
# before a use's start to its end; SPOTS_EMPTY those a distance sensor saw no one at the whole time (a radar reports
# all along, so it can say no one was there; a camera's silence says little: on one house its sink zone fired for a
# third of the sink's uses).
SPOTS = "spots"
SPOTS_EMPTY = "spots_empty"
SPOT_BEFORE_S = 30.0
# HABITS (0.2.20): when a use started, by the house's clock -- its part of the day (WHEN, PARTS_OF_DAY: the hour each
# begins) and whether a weekday or the weekend (DAY) -- and how many of its people were home (PEOPLE: "0", "1", "2",
# "3+"; a person.* entity's state "home"). Each is a hint like any other: a fixture's uses say how often each value
# comes, and a use is likelier the fixture whose uses it's like (a shower at 7 on a weekday, a bath on a weekend night).
WHEN = "when"
DAY = "day"
PEOPLE = "people"
# AN APPLIANCE'S FILL (0.2.26): a machine fills with its heater and pump off, so its power dips. A use is an appliance's
# fill (FILL: the appliance hints' entity ids) when it runs like one (FILL_LPM, FILL_S) and starts in a dip of its power
# inside a run (off FILL_DIP_S, on before and after it), or as a run starts (it turns on within FILL_START_S of the use,
# after FILL_IDLE_S off, and is on for at least FILL_RUN_SHARE of the FILL_RUN_S after). Measured on one house's
# dishwasher (2026-11-25..30, five runs): all 13 dips of 2-3 minutes held a fill of 0.55-0.83 gal/min for 55-94 s, and
# its dips of 12-44 s (the pump pausing) almost never any water. Known once the power after the use is: a later hint.
FILL = "fill"
# A use that was one of a leaking toilet's top-ups (0.2.31: engine.leaks marks them while its alert holds). It belongs
# to no faucet: on one house (2026-12-01) a hundred of them went to the faucet they looked most like and taught it their
# shape. Only a kept appliance, small use or other (an ice maker, a softener) may hold one.
REFILL = "refill"
FILL_LPM = (0.35 * 3.785411784, 1.0 * 3.785411784)
FILL_S = (30.0, 150.0)
FILL_DIP_S = (90.0, 600.0)
FILL_EARLY_S = 30.0
FILL_START_S = 120.0
FILL_IDLE_S = 600.0
FILL_RUN_S = 480.0
FILL_RUN_SHARE = 0.5
FILL_WAIT_S = 600.0
PARTS_OF_DAY = ((0, "night"), (5, "early"), (8, "morning"), (12, "afternoon"), (17, "evening"), (21, "late"))
# The context's own keys; every other key is an appliance's entity id.
OWN_KEYS = frozenset({"room", "rooms", "fans", "after", "humid", "hot", "hot_rate", SPOTS, SPOTS_EMPTY, WHEN, DAY, PEOPLE,
                      FILL, REFILL})
# A use this long or shorter (s) is credited to the room someone left just after it: its motion stopped within STOP_S
# of the end. A shower's room is better told by its humidity and its fan.
SHORT_S = 180.0
STOP_S = 180.0
LEFT_BEGAN_S = 300.0
# THE TANK BUSY: a use that starts within TANK_BUSY_S after a draw of TANK_BUSY_L or more ended gets no hot water said.
# On one house (2026-11-29), sinks just after a shower read cold 26 times in 43, the tank's drop a median 0 (the heater
# recovering), against 0.079 °C/L for the other faucet uses.
TANK_BUSY_S = 900.0
TANK_BUSY_L = 19.0  # about 5 gallons
# HUMIDITY: a room's humidity rose for a use when it climbed this many points (%) within HUMID_S of the start. Measured on
# a house (2026-11-29): its showers raised their bathroom's humidity by a median of 26-34 points, 5 or more in 37 of 38;
# the other bathrooms' stayed flat.
HUMID_RISE = 5.0
HUMID_S = 1200.0
# States that mean off, idle or nothing, whatever the entity.
OFF_STATES = frozenset(
    {"off", "idle", "standby", "stop", "stopped", "none", "unknown", "unavailable", "", "closed", "clear", "not_home",
     "false", "0", "ready", "finished", "end", "pause", "paused", "docked"}
)


@dataclass(frozen=True, slots=True)
class RoomHint:
    entity_id: str
    room: str
    # Activity this long after the start still counts (s). An exhaust fan is often switched on, or turned on by the
    # humidity, a few minutes into a shower, so a fan gets FAN_AFTER_S.
    after_s: float = AFTER_S
    fan: bool = False  # an exhaust fan: its room's strongest sign of a shower or a toilet
    # Its stopping says someone left the room (a motion, occupancy or presence sensor; not a door, open or shut with
    # no one there, nor a light left on)
    presence: bool = True


FAN_AFTER_S = 600.0


@dataclass(frozen=True, slots=True)
class HumidityHint:
    entity_id: str
    room: str


@dataclass(frozen=True, slots=True)
class WaterHeaterHint:
    entity_id: str
    fahrenheit: bool = True


@dataclass(frozen=True, slots=True)
class SpotHint:
    """A sensor that says someone is at a spot: on (a camera's zone, a binary sensor), or a distance this near."""

    entity_id: str
    spot: str
    within: float | None = None  # a distance sensor: someone is there when it reads this or nearer (0: no one seen)
    beyond: float | None = None  # (0.2.22) ...and this or farther: a spot farther from the sensor than another
    # (0.2.21) a distance's own target sensor (a radar's "moving target" for its moving distance): the distance counts
    # only while it's on. A radar keeps its last distance after its target has gone: on one house it read 89 in, the
    # sink, with its moving target clear.
    gate: str | None = None


def _there(state: str | None, within: float | None, beyond: float | None = None) -> bool:
    if within is None:
        return is_on(state)
    v = _num(state)
    return v is not None and 0 < v <= within and (beyond is None or v >= beyond)


@dataclass(frozen=True, slots=True)
class MeterHint:
    """An appliance that counts its own water (a washer's "water consumption", total_increasing). Each rise it reports
    is water it drew since its last reading: the house's uses then, up to that much, are its (`meter_claims`)."""

    entity_id: str
    name: str
    to_liters: float = 1.0  # its unit, in liters


# A METER'S READINGS come late and in steps (a washer's every ~15 minutes while it runs, each a few minutes after its
# fill: on one house a 5.1 gal fill at 14:29 was read at 14:37). A rise claims the uses that started since the reading
# before it (no more than METER_WINDOW_S before), and a little before (METER_EARLY_S), of METER_MIN_L or more, biggest
# first, as long as they add up to no more than the rise and a tenth -- never one `skip` says is another fixture's (a
# kept toilet's flush, a shower: the house's other water while the machine runs).
METER_WINDOW_S = 1200.0
METER_EARLY_S = 120.0
METER_MIN_L = 0.25 * 3.785411784
METER_OVER = 1.1
METER_UNITS = {"gal": 3.785411784, "l": 1.0, "L": 1.0, "m³": 1000.0, "ft³": 28.316846592, "CCF": 2831.6846592}


def meter_claims(records, line: Timeline, to_liters: float = 1.0, skip=lambda r: False,
                 held: frozenset[str] | set[str] = frozenset()) -> set[str]:
    """The ids of the uses a meter's rises claim (each rise: the uses since the reading before, biggest first, up to
    the rise and a tenth). `records` are the house's uses, any order; `line` the meter's readings; `held` the uses it
    claimed already (0.2.37: it claims again as later uses come in, and each rise's own come out of its share first)."""
    out: set[str] = set()
    prev_t, prev_v = None, None
    by_start = sorted(records, key=lambda r: r.start)
    for t, state in zip(line.times, line.states):
        v = _num(state)
        if v is None:
            continue
        if prev_v is not None and v > prev_v:
            budget = (v - prev_v) * to_liters * METER_OVER
            since = max(prev_t, t - METER_WINDOW_S) - METER_EARLY_S
            took = 0.0
            for r in by_start:
                if since <= r.start <= t and r.id in held and r.id not in out:
                    out.add(r.id)
                    took += r.volume
            for r in sorted((r for r in by_start if since <= r.start <= t and r.volume >= METER_MIN_L
                             and r.id not in out and r.id not in held and not skip(r)), key=lambda r: -r.volume):
                if took + r.volume <= budget:
                    out.add(r.id)
                    took += r.volume
        if prev_v is None or v != prev_v:
            prev_t, prev_v = t, v
    return out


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

    def stops_after(self, t: float, within: float) -> float | None:
        """When it next turns off after t, if it was on at t (or came on after) and turns off by t + within."""
        i = bisect.bisect_right(self.times, t) - 1
        j = max(i, 0)
        was_on = i >= 0 and is_on(self.states[i])
        for k in range(j + 1, len(self.times)):
            if self.times[k] > t + within:
                return None
            if is_on(self.states[k]):
                was_on = True
            elif was_on:
                return self.times[k]
        return None

    def stretch(self, t: float, on_above: float | None) -> tuple[float | None, float | None, bool]:
        """The stretch of one state, on or off, that t is in: when it began (None: before what's kept) and ended (None:
        not yet), and whether it was on."""
        i = bisect.bisect_right(self.times, t) - 1
        if i < 0:
            return None, (self.times[0] if self.times else None), False
        on = is_on(self.states[i], on_above)
        b = i
        while b > 0 and is_on(self.states[b - 1], on_above) == on:
            b -= 1
        e = i + 1
        while e < len(self.times) and is_on(self.states[e], on_above) == on:
            e += 1
        return (self.times[b] if b > 0 else None), (self.times[e] if e < len(self.times) else None), on

    def on_share(self, a: float, b: float, on_above: float | None) -> float:
        """The share of a..b it was on."""
        if b <= a:
            return 0.0
        total, t, st = 0.0, a, self.state_at(a)
        for k in range(bisect.bisect_right(self.times, a), bisect.bisect_right(self.times, b)):
            if is_on(st, on_above):
                total += self.times[k] - t
            t, st = self.times[k], self.states[k]
        if is_on(st, on_above):
            total += b - t
        return total / (b - a)

    def on_within(self, t: float, within: float, on_above: float | None = None) -> bool:
        """On at any time from t - within to t + within."""
        if is_on(self.state_at(t - within), on_above):
            return True
        lo = bisect.bisect_right(self.times, t - within)
        hi = bisect.bisect_right(self.times, t + within)
        return any(is_on(st, on_above) for st in self.states[lo:hi])

    def values_between(self, a: float, b: float) -> list[str]:
        """Every state in force from a to b."""
        lo = max(bisect.bisect_right(self.times, a) - 1, 0)
        hi = bisect.bisect_right(self.times, b)
        return self.states[lo:hi]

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
    water_heater: WaterHeaterHint | None = None
    humidity: list[HumidityHint] = field(default_factory=list)
    meters: list[MeterHint] = field(default_factory=list)
    spots: list[SpotHint] = field(default_factory=list)
    people: list[str] = field(default_factory=list)  # person.* entity ids
    timezone: str | None = None  # the house's, for WHEN and DAY (None: no habits said)
    # (0.2.29) each appliance's own fill shape, tuned from its fills (engine.tune): {entity id: ((L/min lo, hi),
    # (s lo, hi))}; FILL_LPM and FILL_S where none is
    fill_profiles: dict[str, tuple[tuple[float, float], tuple[float, float]]] = field(default_factory=dict)

    @property
    def entity_ids(self) -> list[str]:
        out = [h.entity_id for h in self.rooms] + [h.entity_id for h in self.appliances] + [h.entity_id for h in self.humidity]
        out += [h.entity_id for h in self.meters] + [h.entity_id for h in self.spots] + list(self.people)
        out += [h.gate for h in self.spots if h.gate]
        return out + [self.water_heater.entity_id] if self.water_heater else out

    @property
    def later(self) -> bool:
        """Something about a use is known only a while after it: its hot water, its humidity, an appliance's fill."""
        return self.water_heater is not None or bool(self.humidity) or any(h.on_above is not None for h in self.appliances)

    def humid_rooms(self, start: float, timelines: dict[str, Timeline]) -> dict[str, str]:
        """The rooms whose humidity rose by HUMID_RISE within HUMID_S of the start (empty when none did)."""
        rooms = set()
        for h in self.humidity:
            line = timelines.get(h.entity_id)
            if line is None:
                continue
            before = _num(line.state_at(start))
            after = [x for v in line.values_between(start, start + HUMID_S) if (x := _num(v)) is not None]
            if before is not None and after and max(after) - before >= HUMID_RISE:
                rooms.add(h.room)
        return {HUMID: ",".join(sorted(rooms))} if rooms else {}

    def later_context(self, start: float, end: float, volume_l: float, timelines: dict[str, Timeline],
                      tank_busy: bool = False) -> dict[str, str]:
        """What is known only a while after a use: its hot water, the rooms whose humidity rose, and the appliance it
        filled. With tank_busy (a big draw just before it: the tank still recovering, its heater on), no hot water is
        said: the tank's reading then says the draw before it, not this use."""
        hot = {} if tank_busy else self.hot_water(start, end, volume_l, timelines)
        return {**hot, **self.humid_rooms(start, timelines), **self.fills(start, end, volume_l, timelines)}

    def fills(self, start: float, end: float, volume_l: float, timelines: dict[str, Timeline]) -> dict[str, str]:
        """The appliances this use is a fill of (FILL): it runs like a fill, as its power dips in a run or as a run
        starts."""
        secs = end - start
        if secs <= 0:
            return {}
        lpm = volume_l / secs * 60
        out = []
        for h in self.appliances:
            if h.on_above is None or not (line := timelines.get(h.entity_id)):
                continue
            flows, lengths = self.fill_profiles.get(h.entity_id, (FILL_LPM, FILL_S))
            if flows[0] <= lpm <= flows[1] and lengths[0] <= secs <= lengths[1] and (
                    _in_dip(line, h.on_above, start) or _run_starts(line, h.on_above, start)):
                out.append(h.entity_id)
        return {FILL: ",".join(out)} if out else {}

    def hot_water(self, start: float, end: float, volume_l: float, timelines: dict[str, Timeline]) -> dict[str, str]:
        """How hot a use was, from the tank's drop while it ran and a while after (empty when there's no telling)."""
        wh = self.water_heater
        line = timelines.get(wh.entity_id) if wh else None
        if wh is None or line is None or volume_l <= 0:
            return {}

        before = _num(line.state_at(start))
        during = [x for v in line.values_between(start, end + HOT_LAG_S) if (x := _num(v)) is not None]
        if before is None or not during:
            return {}
        drop = max(0.0, before - min(during)) * (5 / 9 if wh.fahrenheit else 1.0)
        rate = drop / volume_l
        kind = "cold" if rate < COLD_BELOW else "hot" if rate >= HOT_FROM else "warm"
        return {HOT: kind, HOT_RATE: f"{rate:.4f}"}

    def context(self, t: float, timelines: dict[str, Timeline], end: float | None = None) -> dict[str, str]:
        """What the hints say of a use that started at t (and ended at end, when it's known)."""
        out: dict[str, str] = {}
        room = (self.room_left(t, end, timelines) if end is not None and end - t <= SHORT_S else None) or self.room_at(t, timelines)
        if room:
            out[ROOM] = room
        active = self.active_rooms(t, timelines)
        if active:
            out[ROOMS] = ",".join(sorted(active))
        fans = self.active_rooms(t, timelines, fans_only=True)
        if fans:
            out[FANS] = ",".join(sorted(fans))
        for h in self.appliances:
            tl = timelines.get(h.entity_id)
            out[h.entity_id] = "on" if tl and tl.on_within(t, h.within_s, h.on_above) else "off"
        out.update(self.spot_context(t, end if end is not None else t, timelines))
        out.update(self.habits(t, timelines))
        return out

    def habits(self, t: float, timelines: dict[str, Timeline]) -> dict[str, str]:
        """Its part of the day and its day (the house's clock), and how many people were home."""
        out: dict[str, str] = {}
        if self.timezone is not None:
            local = dt.datetime.fromtimestamp(t, ZoneInfo(self.timezone))
            out[WHEN] = next(name for hour, name in reversed(PARTS_OF_DAY) if local.hour >= hour)
            out[DAY] = "weekend" if local.weekday() >= 5 else "weekday"
        said = [st for eid in self.people if (line := timelines.get(eid)) is not None
                and (st := line.state_at(t)) not in (None, "unknown", "unavailable")]
        if said:
            home = sum(1 for st in said if st == "home")
            out[PEOPLE] = str(home) if home < 3 else "3+"
        return out

    def spot_context(self, start: float, end: float, timelines: dict[str, Timeline]) -> dict[str, str]:
        """The spots someone was at for a use (SPOTS), and those a distance sensor saw no one at (SPOTS_EMPTY)."""
        there, empty = set(), set()
        a = start - SPOT_BEFORE_S
        for h in self.spots:
            line = timelines.get(h.entity_id)
            gate = timelines.get(h.gate) if h.gate else None
            if line is None or line.state_at(a) is None or (h.gate and (gate is None or gate.state_at(a) is None)):
                continue  # (not reporting yet: says nothing)
            # (what it said at the start of the window and at each change in it, of the reading and of its gate)
            times = [a, *(t for ln in (line, gate) if ln is not None for t in ln.times if a < t <= end)]
            said = [(line.state_at(t), gate.state_at(t) if gate is not None else "on") for t in sorted(times)]
            if any(is_on(g) and _there(st, h.within, h.beyond) for st, g in said):
                there.add(h.spot)
            elif h.within is not None and all(
                    g not in ("unknown", "unavailable") and (not is_on(g) or _num(st) is not None) for st, g in said):
                empty.add(h.spot)  # (no target at all, or one farther than `within`, the whole time)
        out = {}
        if there:
            out[SPOTS] = ",".join(sorted(there))
        if empty - there:
            out[SPOTS_EMPTY] = ",".join(sorted(empty - there))
        return out

    def active_rooms(self, t: float, timelines: dict[str, Timeline], fans_only: bool = False) -> set[str]:
        """Every room that turned active within RECENT_S before t (or AFTER_S after). A light left on, or someone
        sitting still for longer, doesn't count: in a busy house that would be most rooms most of the time."""
        out = set()
        for h in self.rooms:
            tl = timelines.get(h.entity_id)
            if tl is None or h.room in out or (fans_only and not h.fan):
                continue
            onset = tl.last_onset(t + h.after_s)
            if onset is not None and onset >= t - RECENT_S:
                out.add(h.room)
        return out

    def room_left(self, start: float, end: float, timelines: dict[str, Timeline]) -> str | None:
        """The room someone left just after a use: its motion or occupancy began within LEFT_BEGAN_S before the start
        (or just after it) and stopped within STOP_S after the end. Of several, the one that stopped first."""
        best, best_stop = None, math.inf
        for h in self.rooms:
            tl = timelines.get(h.entity_id)
            if tl is None or not h.presence or h.fan or not h.entity_id.startswith("binary_sensor."):
                continue
            onset = tl.last_onset(start + h.after_s)
            if onset is None or onset < start - LEFT_BEGAN_S:
                continue
            stop = tl.stops_after(end, STOP_S)
            if stop is not None and stop < best_stop:
                best, best_stop = h.room, stop
        return best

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
            onset = tl.last_onset(t + h.after_s)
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
            "rooms": [{"entity_id": h.entity_id, "room": h.room, "after_s": h.after_s, "fan": h.fan, "presence": h.presence}
                      for h in self.rooms],
            "water_heater": {"entity_id": self.water_heater.entity_id, "fahrenheit": self.water_heater.fahrenheit}
            if self.water_heater else None,
            "humidity": [{"entity_id": h.entity_id, "room": h.room} for h in self.humidity],
            "meters": [{"entity_id": h.entity_id, "name": h.name, "to_liters": h.to_liters} for h in self.meters],
            "spots": [{"entity_id": h.entity_id, "spot": h.spot, "within": h.within, "beyond": h.beyond, "gate": h.gate}
                      for h in self.spots],
            "people": list(self.people),
            "habits": self.timezone is not None,
            "appliances": [
                {"entity_id": h.entity_id, "name": h.name, "on_above": h.on_above, "within_s": h.within_s}
                for h in self.appliances
            ],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Hints:
        return cls(
            rooms=[RoomHint(r["entity_id"], r["room"], r.get("after_s", AFTER_S), r.get("fan", False), r.get("presence", True))
                   for r in data.get("rooms", [])],
            water_heater=WaterHeaterHint(data["water_heater"]["entity_id"], data["water_heater"].get("fahrenheit", True))
            if data.get("water_heater") else None,
            appliances=[
                ApplianceHint(a["entity_id"], a["name"], a.get("on_above"), a.get("within_s", 0.0))
                for a in data.get("appliances", [])
            ],
            humidity=[HumidityHint(h["entity_id"], h["room"]) for h in data.get("humidity", [])],
        )


def _in_dip(line: Timeline, on_above: float, t: float) -> bool:
    """t is in a dip of the power (or just before it): off FILL_DIP_S, inside a run (on before it and after)."""
    for at in (t, t + FILL_EARLY_S):
        began, ended, on = line.stretch(at, on_above)
        if not on and began is not None and ended is not None and FILL_DIP_S[0] <= ended - began <= FILL_DIP_S[1]:
            return began - FILL_EARLY_S <= t <= ended
    return False


def _run_starts(line: Timeline, on_above: float, t: float) -> bool:
    """A run starts within FILL_START_S of t: it turns on after FILL_IDLE_S off, and stays on most of FILL_RUN_S."""
    for k, when in enumerate(line.times):
        if when < t - FILL_START_S or when > t + FILL_START_S:
            continue
        if not is_on(line.states[k], on_above) or (k > 0 and is_on(line.states[k - 1], on_above)):
            continue
        began, _, on = line.stretch(when - 1, on_above)
        if not on and (began is None or when - began >= FILL_IDLE_S) and \
                line.on_share(when, when + FILL_RUN_S, on_above) >= FILL_RUN_SHARE:
            return True
    return False


def _num(v: str | None) -> float | None:
    try:
        return float(v) if v is not None else None
    except ValueError:
        return None
