"""Flowprint inside Home Assistant: the engine fed from the flow sensor and the hint sensors, kept in storage.

Everything that decides something is the engine's (engine/); this file only listens, converts, keeps and tells.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Callable
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTemperature, UnitOfVolumeFlowRate
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_state_report_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import VolumeFlowRateConverter
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .const import (
    BLIP_S,
    CATCH_UP_S,
    CONF_APPLIANCES,
    CONF_AWAY_ENTITY,
    CONF_CLOSE_VALVE,
    CONF_CONTINUOUS_MINUTES,
    CONF_FLOW_SENSOR,
    CONF_HISTORY_DAYS,
    CONF_INVENTORY,
    CONF_QUIET_FROM,
    CONF_QUIET_TO,
    CONF_ROOMS,
    CONF_SPOTS,
    CONF_VALVE,
    CONF_WATER_HEATER,
    DEFAULT_CONTINUOUS_MINUTES,
    DEFAULT_HISTORY_DAYS,
    DEFAULT_QUIET_FROM,
    DEFAULT_QUIET_TO,
    DOMAIN,
    DRY_MACHINE_WORDS,
    EVENT_LEAK,
    EVENT_TAUGHT,
    EVENT_USE,
    KEEP_DAYS,
    LABEL_AFTER_S,
    SAVE_DELAY_S,
    SIGNAL_FIXTURES,
    SIGNAL_LIVE,
    SIGNAL_UPDATE,
    STORE_VERSION,
    TEACH_APPLIANCE_MAX_MIN,
    TEACH_FALL_HOLD_S,
    TEACH_FALL_LPM,
    TEACH_FALL_SHARE,
    TEACH_FALL_STILL_LPM,
    TEACH_RISE_LPM,
    TEACH_START_SLACK_S,
    TEACH_WAIT_MIN,
    TICK_S,
    TIMELINE_KEEP_S,
)
from .engine import (
    GPM,
    Alert,
    ApplianceHint,
    Book,
    FixtureError,
    Hints,
    HumidityHint,
    LeakSettings,
    LeakWatch,
    Reading,
    Record,
    RoomHint,
    Run,
    Splitter,
    Timeline,
    WaterHeaterHint,
)
from .engine.checks import DAYS as CHECK_DAYS
from .engine.checks import Finding, moved_share, self_check
from .engine.fixtures import Part
from .engine.hints import (
    FAN_AFTER_S,
    FILL_WAIT_S,
    HOT_LAG_S,
    HUMID_S,
    METER_UNITS,
    METER_WINDOW_S,
    REFILL,
    MeterHint,
    SpotHint,
    meter_claims,
)
from .engine.leaks import mark_refills
from .engine.tune import REFILL_KEYS, Tuned, tune, tune_refills

_LOGGER = logging.getLogger(__name__)

# How Flowprint reads hints into a use's context; a new one rereads the kept uses once (0.2.14: the tank busy after a big
# draw, the sink just after a shower; 0.2.31: a meter may claim a kept shower's use when its bathroom was empty).
CONTEXT_VERSION = 5
# (0.2.38) How the appliances' own meters claim uses (0.2.37's rules): a newer one claims the last RECLAIM_DAYS again, once,
# from the recorder's readings -- only the meters', so the uses' other context (older than the recorder keeps) stays.
CLAIMS_VERSION = 2
RECLAIM_DAYS = 7

AWAY_STATES = {"armed_away", "armed_vacation", "not_home", "away", "on", "0"}


def _as_float(state: str | None) -> float | None:
    try:
        return float(state) if state is not None else None
    except ValueError:
        return None


def to_lpm(state: State) -> float | None:
    """A flow sensor's state in L/min (None when it has no number)."""
    if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        value = float(state.state)
    except ValueError:
        return None
    unit = state.attributes.get("unit_of_measurement") or UnitOfVolumeFlowRate.LITERS_PER_MINUTE
    try:
        return max(0.0, VolumeFlowRateConverter.convert(value, unit, UnitOfVolumeFlowRate.LITERS_PER_MINUTE))
    except Exception:  # noqa: BLE001 -- a unit HA can't convert: treat as L/min rather than fail every reading
        return max(0.0, value)


def room_of(hass: HomeAssistant, entity_id: str) -> str | None:
    """The name of the area an entity is in (its own, or its device's)."""
    ent = er.async_get(hass).async_get(entity_id)
    if ent is None:
        return None
    area_id = ent.area_id
    if area_id is None and ent.device_id:
        device = dr.async_get(hass).async_get(ent.device_id)
        area_id = device.area_id if device else None
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    return area.name if area else None


def is_dry_machine(entity_id: str, name: str | None = None) -> bool:
    """A machine that draws no water (a dehumidifier): never an appliance hint, whatever its power does."""
    return bool(set(re.split(r"[^a-z0-9]+", f"{entity_id} {name or ''}".lower())) & DRY_MACHINE_WORDS)


def is_fan(entity_id: str) -> bool:
    """An exhaust fan: a fan entity, or a switch named a fan."""
    domain, object_id = entity_id.split(".", 1)
    return domain == "fan" or (domain == "switch" and "fan" in object_id.split("_"))


def device_class(hass: HomeAssistant, entity_id: str) -> str | None:
    st = hass.states.get(entity_id)
    ent = er.async_get(hass).async_get(entity_id)
    return (st.attributes.get("device_class") if st else None) or (ent.device_class or ent.original_device_class if ent else None)


# A door or window is open or shut with no one there: its opening says someone came, not that someone is in the room
NOT_PRESENCE = {"door", "garage_door", "opening", "window"}


def build_hints(hass: HomeAssistant, options: dict[str, Any]) -> Hints:
    rooms, humidity = [], []
    for eid in options.get(CONF_ROOMS, []):
        room = room_of(hass, eid)
        if not room:
            _LOGGER.info("%s is in no area, so it can't say which room water is used in", eid)
        elif eid.startswith("sensor.") and device_class(hass, eid) == "humidity":
            humidity.append(HumidityHint(eid, room))
        elif is_fan(eid):
            rooms.append(RoomHint(eid, room, FAN_AFTER_S, True))
        else:
            rooms.append(RoomHint(eid, room, presence=device_class(hass, eid) not in NOT_PRESENCE))
    appliances = [
        ApplianceHint(a["entity_id"], a.get("name") or a["entity_id"], a.get("on_above"), a.get("within_s", 0.0))
        for a in options.get(CONF_APPLIANCES, [])
        if not is_dry_machine(a["entity_id"], a.get("name"))  # (never a machine that draws no water, even if picked)
    ]
    heater = None
    meters = appliance_meters(hass, [a.entity_id for a in appliances])
    if eid := options.get(CONF_WATER_HEATER):
        st = hass.states.get(eid)
        unit = (st.attributes.get("unit_of_measurement") if st else None) or hass.config.units.temperature_unit
        heater = WaterHeaterHint(eid, fahrenheit=unit == UnitOfTemperature.FAHRENHEIT)
    spots = [SpotHint(eid, sp["spot"], sp.get("within") if eid.startswith("sensor.") else None,
                      sp.get("beyond") if eid.startswith("sensor.") else None,
                      distance_gate(hass, eid) if eid.startswith("sensor.") else None)
             for sp in options.get(CONF_SPOTS, []) for eid in sp.get("sensors", [])
             if not eid.startswith("sensor.") or sp.get("within")]  # (a distance sensor needs its "within")
    # (everyone, from the registry so they're there while Home Assistant starts; no setting)
    from homeassistant.helpers import entity_registry as er

    people = sorted({e.entity_id for e in er.async_get(hass).entities.values() if e.domain == "person"}
                    | set(hass.states.async_entity_ids("person")))
    return Hints(rooms=rooms, appliances=appliances, water_heater=heater, humidity=humidity, meters=meters, spots=spots,
                 people=people, timezone=hass.config.time_zone)


def distance_gate(hass: HomeAssistant, eid: str) -> str | None:
    """A distance sensor's own target sensor, on its device (a radar's "..._moving_target" for its
    "..._moving_distance"): found, not picked."""
    from homeassistant.helpers import entity_registry as er

    ents = er.async_get(hass)
    entry = ents.async_get(eid)
    named = "binary_sensor." + eid.split(".", 1)[1].replace("_distance", "_target")
    if (e := ents.async_get(named)) is not None and (entry is None or e.device_id == entry.device_id):
        return named
    if entry is None or entry.device_id is None:
        return None
    kind = next((w for w in ("moving", "move", "still", "static") if w in eid), None)
    found = [e.entity_id for e in er.async_entries_for_device(ents, entry.device_id)
             if e.domain == "binary_sensor" and "target" in e.entity_id and (kind is None or kind in e.entity_id)]
    return found[0] if len(found) == 1 else None


def _profiles(stored: dict[str, Any]) -> dict[str, tuple[tuple[float, float], tuple[float, float]]]:
    """Tuned fill shapes as stored (lists) to the hints' tuples."""
    return {k: (tuple(v[0]), tuple(v[1])) for k, v in (stored or {}).items()}


def spot_fixtures(options: dict[str, Any]) -> dict[str, str]:
    return {sp["spot"]: sp["fixture"] for sp in options.get(CONF_SPOTS, []) if sp.get("fixture")}


def appliance_meters(hass: HomeAssistant, appliances: list[str]) -> list[MeterHint]:
    """The water meters of the appliances set up (0.2.17): a sensor on an appliance's own device that counts water
    (device class water, total_increasing), like a washer's "water consumption". Found, not picked: nothing to set up."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    ents, devs = er.async_get(hass), dr.async_get(hass)
    out: dict[str, MeterHint] = {}
    for eid in appliances:
        entry = ents.async_get(eid)
        if entry is None or entry.device_id is None:
            continue
        for other in er.async_entries_for_device(ents, entry.device_id):
            if other.domain != "sensor" or other.entity_id in out or other.disabled_by is not None:
                continue
            # (from the registry, so it's found while Home Assistant starts, before the appliance's integration has
            # given it a state; the state only if the registry doesn't say)
            st = hass.states.get(other.entity_id)
            attrs = st.attributes if st is not None else {}
            unit = other.unit_of_measurement or attrs.get("unit_of_measurement")
            dc = other.device_class or other.original_device_class or attrs.get("device_class")
            sc = (other.capabilities or {}).get("state_class") or attrs.get("state_class")
            if dc == "water" and sc == "total_increasing" and unit in METER_UNITS:
                dev = devs.async_get(entry.device_id)
                name = (dev.name_by_user or dev.name) if dev else None
                out[other.entity_id] = MeterHint(other.entity_id, name or other.entity_id, METER_UNITS[unit])
    return list(out.values())


class Flowprint:
    """One house's Flowprint: the splitter, the book, the hints and the leak checks."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.flow_sensor: str = entry.data[CONF_FLOW_SENSOR]
        opts = entry.options
        self.hints = build_hints(hass, dict(opts))
        self.settings = LeakSettings(
            continuous_s=60.0 * opts.get(CONF_CONTINUOUS_MINUTES, DEFAULT_CONTINUOUS_MINUTES),
            quiet_from=int(opts.get(CONF_QUIET_FROM, DEFAULT_QUIET_FROM)),
            quiet_to=int(opts.get(CONF_QUIET_TO, DEFAULT_QUIET_TO)),
            timezone=hass.config.time_zone,
        )
        self.settings.certain_s = max(self.settings.certain_s, 2 * self.settings.continuous_s)
        self.store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.book = Book(keep_days=KEEP_DAYS)
        self.book.inventory = dict(opts.get(CONF_INVENTORY) or {})
        self.book.meters = {h.entity_id for h in self.hints.meters}
        self.book.humid_rooms = {h.room for h in self.hints.humidity}
        self.book.spot_fixtures = spot_fixtures(dict(opts))
        self.book.appliances = {h.entity_id: h.name for h in self.hints.appliances}
        self.splitter = Splitter(shapes=self._shape_cost)
        self.leaks = LeakWatch(self.book, self.settings)
        self.timelines: dict[str, Timeline] = {}
        self.last_use: Record | None = None
        self.history_done = False
        self._hints_read: dict | None = None
        self._claims_read = CLAIMS_VERSION
        self.history_status = "waiting"
        self._unsubs: list[CALLBACK_TYPE] = []
        self._hot_pending: dict[str, CALLBACK_TYPE] = {}
        # (0.2.34) RESTARTS: the end of the last run taken (the meter is read back from there after a restart), the
        # uses whose later word (humidity, hot water) a restart cut off, and the live readings held while the recorder is
        # read back (None when not catching up)
        self._caught_to: float | None = None
        self._later_due: list[str] = []
        self._catching: list[tuple[Reading, bool, bool]] | None = None
        self._stopped_at: float | None = None  # (when Home Assistant last stopped)
        self._blip: Reading | None = None
        self._valve_closed_for: float | None = None
        # RUNNING NOW: the fixture a person said the water running now is ({run, fixture_id, at}), put on its use when it
        # ends; and what the select last showed, so it's told only when that changes
        self.live_label: dict[str, Any] | None = None
        self._live_shown: Any = None
        # TEACHING: a person runs one fixture on its own so Flowprint learns it ({fixture_id or name and kind, until, once,
        # uses, liters, seconds, clean}); and what the last teaching learned
        self.teaching: dict[str, Any] | None = None
        self.last_taught: dict[str, Any] | None = None
        self.verify_skipped: set[str] = set()  # uses a person skipped on Verify uses (not asked again until a restart)
        # (0.2.28) what each appliance's own meter counted, by local day ({meter: {"2026-11-30": liters}}), and the
        # self-check's last findings
        self.meter_days: dict[str, dict[str, float]] = {}
        self.health: dict[str, Any] = {"at": None, "findings": []}
        # (0.2.29) the numbers Flowprint tuned itself (engine.tune): {"fills": {appliance: profile}, "previous": the
        # ones before the last change, "changed": when, "log": what it tried, newest last}
        self.tuning: dict[str, Any] = {"fills": {}, "refills": {}, "previous": None, "changed": None, "log": []}
        self._lesson: dict[str, Any] | None = None  # the last teaching, for forget_lesson
        self.listeners: list[Callable[[], None]] = []

    # --- start and stop ---

    async def async_start(self) -> None:
        data = await self.store.async_load() or {}
        if data.get("book"):
            self.book = Book.from_dict(data["book"], keep_days=KEEP_DAYS)
            self.book.inventory = dict(self.entry.options.get(CONF_INVENTORY) or {})
            self.book.meters = {h.entity_id for h in self.hints.meters}
            self.book.humid_rooms = {h.room for h in self.hints.humidity}
            self.book.spot_fixtures = spot_fixtures(dict(self.entry.options))
            self.book.appliances = {h.entity_id: h.name for h in self.hints.appliances}
            self.leaks = LeakWatch(self.book, self.settings)
        self.history_done = bool(data.get("history_done"))
        self.meter_days = {k: dict(v) for k, v in (data.get("meter_days") or {}).items()}
        self.health = data.get("health") or self.health
        self.tuning = {**self.tuning, **(data.get("tuning") or {})}
        self.hints.fill_profiles = _profiles(self.tuning["fills"])
        self._apply_refills()
        self.history_status = "done" if self.history_done else "waiting"
        self._hints_read = data.get("hints")  # the hints the uses' contexts were last read with
        self._claims_read = data.get("claims_version", 1)  # how the meters' claims were last made (CLAIMS_VERSION)
        now = dt_util.utcnow().timestamp()
        for eid in self.hints.entity_ids:
            line = self.timelines.setdefault(eid, Timeline())
            if (st := self.hass.states.get(eid)) is not None:
                line.add(st.last_changed.timestamp(), st.state)
        self._stopped_at = data.get("stopped_at")
        self._caught_to = data.get("caught_to")
        self._later_due = list(data.get("later_due") or [])
        catch_up = self.history_done and self._caught_to is not None and "recorder" in self.hass.config.components
        if catch_up:
            self._catching = []  # (live readings wait until the recorder's are read)
        else:
            self._later_due = []
            if (st := self.hass.states.get(self.flow_sensor)) is not None and (flow := to_lpm(st)) is not None and flow > 0:
                self.splitter.feed(Reading(now, flow))
        if self._caught_to is None:
            self._caught_to = now  # (0.2.34's first start: from here on)
        self._unsubs += [
            async_track_state_change_event(self.hass, [self.flow_sensor], self._on_flow),
            async_track_state_report_event(self.hass, [self.flow_sensor], self._on_flow_report),
            async_track_time_interval(self.hass, self._tick, dt.timedelta(seconds=TICK_S)),
            async_track_time_change(self.hass, self._nightly, hour=3, minute=30, second=0),
        ]
        if self.hints.entity_ids:
            self._unsubs.append(async_track_state_change_event(self.hass, self.hints.entity_ids, self._on_hint))
        if self.history_done and self._hints_read != self._hints_mark() and self.book.records:
            self.entry.async_create_background_task(self.hass, self._reread_hints(now), "flowprint hints")
        elif self.history_done:
            self._hints_read = self._hints_mark()
        if not self.history_done:
            self._claims_read = CLAIMS_VERSION  # (the history read claims with today's rules)
            self.entry.async_create_background_task(self.hass, self._read_history(now), "flowprint history")
        elif self._claims_read < CLAIMS_VERSION and self.hints.meters and self.book.records:
            self.entry.async_create_background_task(self.hass, self._reclaim(now), "flowprint meters")
        if catch_up:
            self.entry.async_create_background_task(self.hass, self._catch_up(now), "flowprint catch-up")

    async def async_stop(self) -> None:
        for unsub in [*self._unsubs, *self._hot_pending.values()]:
            unsub()
        self._unsubs.clear()
        self._later_due = list(dict.fromkeys([*self._later_due, *self._hot_pending]))
        self._hot_pending.clear()
        self._stopped_at = dt_util.utcnow().timestamp()
        # (a use still running is read back from the recorder at the next start, whole; without a recorder, or before
        # the history was read, it ends here, as lost)
        if not (self.history_done and "recorder" in self.hass.config.components) and (
                run := self.splitter.finish(dt_util.utcnow().timestamp())) is not None:
            self._take_run(run)
        await self.store.async_save(self._data())

    def _hints_mark(self) -> dict[str, Any]:
        """What the uses' contexts were read with: the hints, and how Flowprint reads them (CONTEXT_VERSION). A change
        to either reads the hint sensors' history again for the uses kept."""
        return {**self.hints.to_dict(), "context_version": CONTEXT_VERSION}

    def _data(self) -> dict[str, Any]:
        return {"book": self.book.to_dict(), "history_done": self.history_done, "hints": self._hints_read,
                "meter_days": self.meter_days, "health": self.health, "tuning": self.tuning,
                "caught_to": self._caught_to, "later_due": list(dict.fromkeys([*self._later_due, *self._hot_pending])),
                "stopped_at": self._stopped_at, "claims_version": self._claims_read}

    def _shape_cost(self, flow: float, duration: float) -> float | None:
        """(0.2.35) The splitter weighs a run's ways to be explained by the fixtures kept now (the book may be
        replaced as the store loads)."""
        return self.book.shape_cost(flow, duration)

    def save(self) -> None:
        self.store.async_delay_save(self._data, SAVE_DELAY_S)

    # --- what the entities read ---

    def kept(self) -> list:
        return [f for f in self.book.fixtures.values() if f.confirmed and not f.ignored]

    def today_start(self) -> float:
        return dt_util.start_of_local_day().timestamp()

    def changed(self, fixtures: bool = False) -> None:
        if fixtures:
            async_dispatcher_send(self.hass, f"{SIGNAL_FIXTURES}_{self.entry.entry_id}")
        async_dispatcher_send(self.hass, f"{SIGNAL_UPDATE}_{self.entry.entry_id}")

    # --- listening ---

    @callback
    def _on_flow(self, event: Event[EventStateChangedData]) -> None:
        if (st := event.data["new_state"]) is None:
            return
        old = event.data.get("old_state")
        self._feed(Reading(st.last_changed.timestamp(), to_lpm(st)),
                   fresh=old is None or old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN))

    @callback
    def _on_flow_report(self, event) -> None:
        """The same value reported again: a steady flow still flowing."""
        if (st := event.data.get("new_state")) is None:
            return
        flow = to_lpm(st)
        if flow and self.splitter.running:
            self._feed(Reading(st.last_reported.timestamp(), flow), report=True)

    def _feed(self, reading: Reading, report: bool = False, fresh: bool = False) -> None:
        """A reading in (report: the same value again; fresh: the sensor's first after it was away)."""
        if self._catching is not None:  # (the recorder is being read back: this waits its turn)
            self._catching.append((reading, report, fresh))
            return
        # (0.2.34) the zero a meter may report as it comes back (Home Assistant starting, before its first reading: the
        # house's Droplet, 2026-12-02, 0 for 3 s in a shower): held, and dropped if water flows again within BLIP_S
        if fresh and not report and reading.flow == 0 and self.splitter.running:
            self._blip = reading
            return
        if (blip := self._blip) is not None:
            self._blip = None
            if not (reading.flow and reading.t - blip.t <= BLIP_S):
                self._feed(blip)
        if report:  # keeps a steady run from looking like a lost sensor; adds no change of its own
            self.splitter.touch(reading.t)
            # (a lesson's water settled at a trickle: the meter repeats the same reading, which comes as a report)
            if self._lesson_fell(reading) and (run := self.splitter.cut(reading.t)) is not None:
                self._take_run(run)
                self.live_changed(reading.t)
            return
        self.teach_started(reading.t)  # (the lesson's water: watched with every reading, the walk-through open or not)
        if (run := self.splitter.feed(reading)) is not None:
            self._take_run(run)
        elif self._lesson_fell(reading) and (run := self.splitter.cut(reading.t)) is not None:
            self._take_run(run)  # (the lesson's water stopped, the meter not at 0: its use ends here)
        self.live_changed(reading.t)

    def _lesson_fell(self, reading: Reading) -> bool:
        """A one-use lesson whose water started has settled back near where the meter stood before it, and held there
        TEACH_FALL_HOLD_S without falling further."""
        tc = self.teaching
        if tc is None or not tc["once"] or tc["started_at"] is None or reading.flow is None or not self.splitter.running:
            return False
        tc["peak"] = peak = max(tc.get("peak", 0.0), reading.flow)
        near = tc["floor"] + max(TEACH_FALL_LPM, TEACH_FALL_SHARE * (peak - tc["floor"]))
        if peak < tc["floor"] + TEACH_RISE_LPM or reading.flow > near:
            tc.pop("fell", None)
            return False
        fell = tc.get("fell")
        if fell is None or reading.flow < fell[1] - TEACH_FALL_STILL_LPM:  # (still falling: the meter's fade)
            tc["fell"] = (reading.t, reading.flow)
            return False
        return reading.t - fell[0] >= TEACH_FALL_HOLD_S

    # --- running now ---

    def now(self, t: float) -> dict[str, Any]:
        """What is running now: the use in progress (its likeliest kept fixtures, and the one a person said), or the
        use that just ended (for LABEL_AFTER_S), or nothing."""
        if self.splitter.running and (lv := self.splitter.live(t)) is not None:
            label = self.live_label if self.live_label and self.live_label["run"] == lv.start else None
            if self.teaching is not None and lv.start <= self.teaching["until"] and self.teaching["fixture_id"]:
                label = {"fixture_id": self.teaching["fixture_id"]}
            guess = self.book.guess_live(lv.level, t - lv.level_since, self.hints.context(lv.level_since, self.timelines))
            return {"running": True, "since": lv.start, "guess": guess, "label": label}
        last = self.last_use
        if last is not None and t - last.end <= LABEL_AFTER_S:
            return {"running": False, "since": last.start, "use": last}
        return {"running": False}

    def live_changed(self, t: float) -> None:
        """Tell Running now, if what it shows changed."""
        n = self.now(t)
        shown = (n.get("running"), n.get("since"), tuple(n.get("guess") or ()), (n.get("label") or {}).get("fixture_id", "-"),
                 n["use"].fixture if n.get("use") else None, bool(self.teaching), (self.last_taught or {}).get("at"))
        if shown != self._live_shown:
            self._live_shown = shown
            async_dispatcher_send(self.hass, f"{SIGNAL_LIVE}_{self.entry.entry_id}")

    def teach(self, t: float, fixture_id: str | None = None, name: str | None = None, kind: str | None = None,
              minutes: float | None = None, appliance: bool = False, announce: bool = False) -> None:
        """Wait for the water to start, and learn the use that follows as this fixture (or a new one by this name). An
        appliance fills many times: every run that starts within `minutes` is its, until then or stop_teaching."""
        if fixture_id is not None and fixture_id not in self.book.fixtures:
            raise FixtureError(f"no fixture {fixture_id}")
        if fixture_id is None and not name:
            raise FixtureError("teach a fixture, or name a new one")
        if appliance:
            kind = kind or "appliance"
        wait = minutes if minutes else (90 if appliance else TEACH_WAIT_MIN)
        self._lesson = None
        now = self.flow_now()
        self.teaching = {"fixture_id": fixture_id, "name": name, "kind": kind, "since": t,
                         "until": t + 60.0 * min(wait, TEACH_APPLIANCE_MAX_MIN), "once": not appliance,
                         "uses": 0, "liters": 0.0, "seconds": 0.0, "clean": True,
                         "floor": now, "started_at": None, "announce": announce}
        self._live_shown = None
        self.live_changed(t)
        if announce:  # (from a button or an action: nothing else on screen says what's happening)
            what = self.book.fixtures[fixture_id].name if fixture_id else name
            self._notify(f"Flowprint is learning {what}", (
                f"Run **{what}** now, the way you usually do, and nothing else"
                + (": every fill in the next " + str(int(wait)) + " minutes counts." if appliance else
                   ". Flowprint starts when the water does (within 2 minutes) and learns it when the water stops.")))

    def _notify(self, title: str, message: str) -> None:
        persistent_notification.async_create(self.hass, message, title=title, notification_id=f"{DOMAIN}_teach")

    def _flow_words(self, lpm: float | None) -> str:
        gal = self.hass.config.units is US_CUSTOMARY_SYSTEM
        v = (lpm or 0.0) / (GPM if gal else 1.0)
        return f"{v:.1f} {'gal' if gal else 'L'}/min"

    def flow_now(self) -> float:
        """What the meter reads now (L/min)."""
        st = self.hass.states.get(self.flow_sensor)
        return (to_lpm(st) or 0.0) if st is not None else 0.0

    def teach_started(self, t: float) -> float | None:
        """When the lesson's water started: the meter rose by TEACH_RISE_LPM above the lowest it read since the lesson
        began (or the water started from nothing after it). None while it hasn't (and once the 2 minutes are up)."""
        tc = self.teaching
        if tc is None:
            return None
        if tc["started_at"] is not None:
            return tc["started_at"]
        if t > tc["until"]:
            return None
        level = self.flow_now()
        tc["floor"] = min(tc["floor"], level)
        fresh = self.splitter.running and (self.splitter.run_start or 0) >= tc["since"] - 2
        if fresh or level >= tc["floor"] + TEACH_RISE_LPM:
            tc["started_at"] = (self.splitter.run_start if fresh else None) or t
            self._live_shown = None
        return tc["started_at"]

    def stop_teaching(self, t: float) -> None:
        if self.teaching is not None:
            self._taught_done(t)

    def forget_lesson(self) -> None:
        """The last teaching learned someone else's water: undo it. A fixture it made goes; uses it moved go back."""
        tc, self._lesson = self._lesson, None
        if not tc:
            raise FixtureError("There's no lesson to forget")
        for item in tc.get("records", []):
            rec = next((r for r in self.book.records if r.id == item["id"]), None)
            if (group := item.get("adopted")) and group["id"] in self.book.fixtures:  # the group it named: unnamed again
                fx = self.book.fixtures[group["id"]]
                fx.name, fx.kind, fx.confirmed = group["name"], group["kind"], False
                fx.parts = [Part(tuple(c), tuple(sp)) for c, sp in group["parts"]]
                if rec is not None:
                    rec.fixture, rec.pinned = item["was"], False
            elif item["new"]:
                if rec is not None and rec.fixture in self.book.fixtures:
                    self.book.remove(rec.fixture)
            elif rec is not None:
                rec.fixture, rec.pinned = item["was"], False
        if self.last_taught is not None:
            self.last_taught["forgotten"] = True
        self.save()
        self.changed(fixtures=True)
        self._live_shown = None
        self.live_changed(dt_util.utcnow().timestamp())

    def lesson_same(self) -> str:
        """The fixture the last lesson made is its look-alike, already kept: they're one fixture, the kept one's name.
        Returns that name."""
        tc, last = self._lesson, self.last_taught or {}
        like = last.get("like")
        if not tc or not like or like["fixture_id"] not in self.book.fixtures or tc["fixture_id"] not in self.book.fixtures:
            raise FixtureError("There's no new fixture from the last lesson to make one with another")
        keep = self.book.merge(like["fixture_id"], tc["fixture_id"])
        self._lesson = None
        last.update({"fixture_id": keep.id, "fixture": keep.name, "merged": True})
        self.save()
        self.changed(fixtures=True)
        self._live_shown = None
        self.live_changed(dt_util.utcnow().timestamp())
        return keep.name

    def _taught_done(self, t: float) -> None:
        tc, self.teaching = self.teaching, None
        self._lesson = tc
        fx = self.book.fixtures.get(tc["fixture_id"]) if tc["fixture_id"] else None
        self.last_taught = {
            "fixture_id": tc["fixture_id"], "fixture": fx.name if fx else tc.get("name"), "uses": tc["uses"],
            "liters": round(tc["liters"], 2), "seconds": round(tc["seconds"]),
            "flow_lpm": round(tc["liters"] / (tc["seconds"] / 60), 2) if tc["seconds"] else None,
            "clean": tc["clean"], "at": dt_util.utc_from_timestamp(t).isoformat(),
            "like": tc.get("like"), "adopted": tc.get("adopted", 0),
        }
        self.hass.bus.async_fire(EVENT_TAUGHT, dict(self.last_taught))
        if tc.get("announce"):
            what = self.last_taught["fixture"]
            if not tc["uses"]:
                self._notify(f"Flowprint learned nothing for {what}", "No water ran in time. Press Teach again when you're ready.")
            else:
                self._notify(f"Flowprint learned {what}", (
                    f"{self._flow_words(self.last_taught['flow_lpm'])} for {self.last_taught['seconds']} s."
                    + ("" if tc["clean"] else " Something else ran at the same time: it learned the larger of the two.")
                    + (f" It had already seen {tc['adopted']} uses like it, unnamed: they're {what}'s now."
                       if tc.get("adopted") else "")
                    + (f" It runs like **{tc['like']['fixture']}**, so water alone won't tell them apart: a use that"
                       f" could be either goes to {tc['like']['fixture']} until you've said a few were {what} on"
                       " Running now. If they're really one fixture, press **Forget last lesson** and teach"
                       f" {tc['like']['fixture']} instead." if tc.get("like") else "")
                    + " Not your water? Press **Forget last lesson** on the Flowprint device."))
        self.save()
        self.changed(fixtures=True)
        self._live_shown = None
        self.live_changed(t)

    def label_now(self, fixture_id: str | None, t: float) -> None:
        """A person says which fixture the water running now is (None: no fixture's), or the use that just ended."""
        if fixture_id is not None and fixture_id not in self.book.fixtures:
            raise FixtureError(f"no fixture {fixture_id}")
        n = self.now(t)
        if n.get("running"):
            self.live_label = {"run": n["since"], "fixture_id": fixture_id, "at": t}
        elif n.get("use") is not None:
            self.book.relabel(n["use"].id, fixture_id)
            self.save()
            self.changed()
        else:
            raise FixtureError("No water is running, and none ran in the last few minutes")
        self._live_shown = None
        self.live_changed(t)

    @callback
    def _on_hint(self, event: Event[EventStateChangedData]) -> None:
        if (st := event.data["new_state"]) is None:
            return
        line = self.timelines.setdefault(event.data["entity_id"], Timeline())
        line.add(st.last_changed.timestamp(), st.state)
        line.prune(st.last_changed.timestamp() - TIMELINE_KEEP_S)
        meter = next((m for m in self.hints.meters if m.entity_id == event.data["entity_id"]), None)
        if meter is not None and event.data["old_state"] is not None:
            self._meter_rose(meter, st)

    def _apply_refills(self) -> None:
        """The refills check's tuned numbers (engine.tune, only ever sharper), on the leak watch's settings."""
        defaults = LeakSettings()
        for key in REFILL_KEYS:
            value = (self.tuning.get("refills") or {}).get(key, getattr(defaults, key))
            setattr(self.settings, key, tuple(value) if isinstance(value, list) else value)

    def _count_meter(self, meter: MeterHint, new: State) -> None:
        """A meter's rise, added to its local day (what the self-check holds the appliance to): from its last reading
        that was a number (0.2.37: not lost to a moment it was unavailable)."""
        line = self.timelines.get(meter.entity_id)
        prev = next((v for s in reversed(line.states[:-1]) if (v := _as_float(s)) is not None), None) if line else None
        now = _as_float(new.state)
        if prev is None or now is None:
            return
        rise = (now - prev) * meter.to_liters
        if rise > 0:
            day = dt_util.as_local(new.last_changed).date().isoformat()
            days = self.meter_days.setdefault(meter.entity_id, {})
            days[day] = days.get(day, 0.0) + rise
            for old_day in sorted(days)[:-30]:  # (a month is plenty)
                del days[old_day]

    def _meter_rose(self, meter: MeterHint, new: State) -> None:
        """An appliance's own meter read again: the uses since its last reading, up to what it counted, are its."""
        self._count_meter(meter, new)
        self._claim_meters()

    def _claim_meters(self) -> None:
        """(0.2.37) What each appliance's own meter counted in the last hour, claimed again: as it reads, as a run ends,
        and as a use's later word comes in. A use comes to the book only when its run ends, often after the reading that
        counted it, and a use waits for its later word (its bathroom's air: was it a shower?); each time, the uses a
        rise already holds come out of its share first."""
        waiting = {*self._hot_pending, *self._later_due}
        recent = self.book.records[-200:]
        claimed, moved = 0, 0
        for meter in self.hints.meters:
            if not (line := self.timelines.get(meter.entity_id)):
                continue
            held = {r.id for r in recent if r.context.get(meter.entity_id) == "on"}
            ids = meter_claims(recent, line, meter.to_liters,
                               lambda r: r.id in waiting or self.book.not_claimable(r), held=held) - held
            if ids:
                claimed += len(ids)
                moved += len(self.book.claimed(meter.entity_id, ids))
                _LOGGER.debug("%s counted %d more uses", meter.entity_id, len(ids))
        if claimed:
            self.save()
            self.changed(fixtures=bool(moved))

    def _away(self) -> bool:
        eid = self.entry.options.get(CONF_AWAY_ENTITY)
        st = self.hass.states.get(eid) if eid else None
        return st is not None and st.state.lower() in AWAY_STATES

    def _take_run(self, run: Run) -> None:
        began: list[Alert] = []
        self._caught_to = max(self._caught_to or 0.0, run.end)
        # (a label said while it ran goes on the use running when it was said, else the longest)
        label, self.live_label = self.live_label, None
        if label is not None and run.uses and label["run"] == run.start:
            label["use"] = next((u for u in run.uses if u.start <= label["at"] <= u.end), max(run.uses, key=lambda u: u.duration))
        # (teaching: of the run's uses that started when the lesson's water did, the biggest is the fixture's -- not
        # the tail of someone else's water the meter was still easing off from; anything beside it makes it less clean)
        tc, taught = None, None
        if self.teaching is not None and run.uses and (rose := self.teach_started(run.end)) is not None:
            mine = [u for u in run.uses if u.start >= rose - TEACH_START_SLACK_S and u.start <= self.teaching["until"]]
            if not mine:  # the rise wasn't split off as a use of its own: the use running when it was seen
                mine = [u for u in run.uses if u.start <= rose <= u.end]
                self.teaching["clean"] = False
            if mine:
                tc, taught = self.teaching, max(mine, key=lambda u: u.volume)
                label = None
                if len(mine) > 1:
                    tc["clean"] = False
        for use in run.uses:
            rec = self.book.add(use, self.hints.context(use.start, self.timelines, use.end))
            if label is not None and label.get("use") is use:
                self.book.relabel(rec.id, label["fixture_id"])
            if use is taught:
                was, new = rec.fixture, tc["fixture_id"] is None
                # (a new fixture: the group of uses like it nobody named, in its room, is it; a kept one of its room it
                # runs like is its look-alike, for the person to say whether they're one)
                room = self.book.room_named(tc["name"]) if new else None
                adopt = next(iter(self.book.lookalikes(rec.id, kept=False, room=room)), None) if new and room else None
                undo = None
                if adopt is not None:
                    group = self.book.fixtures[adopt]
                    undo = {"id": adopt, "name": group.name, "kind": group.kind,
                            "parts": [(p.center, p.spread) for p in group.parts],
                            "uses": sum(1 for r in self.book.uses_of(adopt) if r.id != rec.id)}
                fx = self.book.taught(rec.id, tc["fixture_id"], tc["name"], tc["kind"], adopt=adopt)
                if new:
                    like = next(iter(self.book.lookalikes(rec.id, kept=True, room=room, but=fx.id)), None)
                    tc["like"] = {"fixture_id": like, "fixture": self.book.fixtures[like].name} if like else None
                    tc["adopted"] = undo["uses"] if undo else 0
                tc.setdefault("records", []).append({"id": rec.id, "was": was, "new": new and undo is None, "adopted": undo})
                tc["fixture_id"] = fx.id
                tc["uses"] += 1
                tc["liters"] += rec.volume
                tc["seconds"] += rec.duration
            self.last_use = rec
            if self.hints.later:
                wait = max(HOT_LAG_S if self.hints.water_heater else 0, HUMID_S if self.hints.humidity else 0,
                           FILL_WAIT_S if any(h.on_above is not None for h in self.hints.appliances) else 0)
                self._hot_pending[rec.id] = async_call_later(self.hass, wait + 5, self._hot_later(rec))
            began += self.leaks.use(rec, away=self._away())
            fx = self.book.fixtures.get(rec.fixture) if rec.fixture else None
            # (the other kept fixtures it fits as well: what to offer when asking "was that ...?")
            others = [self.book.fixtures[fid] for fid in self.book.alternatives(rec)]
            self.hass.bus.async_fire(EVENT_USE, {
                "use_id": rec.id, "fixture_id": rec.fixture, "fixture": fx.name if fx else None,
                "kind": fx.kind if fx else None,
                "start": dt_util.utc_from_timestamp(rec.start).isoformat(), "duration_s": round(rec.duration),
                "flow_lpm": round(rec.flow, 2), "volume_l": round(rec.volume, 2), "room": rec.context.get("room"),
                "alternatives": [{"fixture_id": f.id, "fixture": f.name} for f in others],
            })
        if tc is not None and tc["once"]:
            self._taught_done(run.end)
        elif self.teaching is not None and self.teaching["once"] and self.teaching["started_at"] is not None and tc is None:
            self.teaching["started_at"] = None  # (a run that held none of it: watch for the lesson's water again)
        began += self.leaks.live(run.end, None)
        self._announce(began)
        self._claim_meters()  # (0.2.37: a meter may have counted this run's uses before they came)
        self.save()
        self.changed()

    def _hot_later(self, rec: Record):
        """Once the tank and the bathrooms' air have had time to show it: how hot the use was, and where humidity rose."""

        @callback
        def done(_now: dt.datetime) -> None:
            self._hot_pending.pop(rec.id, None)
            rec.context.update(self.hints.later_context(rec.start, rec.end, rec.volume, self.timelines,
                                                        tank_busy=self.book.tank_busy(rec.start)))
            if self.book.settle_fill(rec) or self.book.settle_humid(rec):  # (an appliance's fill, or a shower, known
                self.changed()  # now: its)
            self._claim_meters()  # (0.2.37: its air, and an appliance's power, known now)
            self.save()

        return done

    @callback
    def _tick(self, now: dt.datetime) -> None:
        t = now.timestamp()
        if (blip := self._blip) is not None and t - blip.t > BLIP_S:  # (no water after it: the zero was real)
            self._blip = None
            self._feed(blip)
        if self.teaching is not None and not self.splitter.running and t > self.teaching["until"]:
            self._taught_done(t)
        self.live_changed(t)
        before = set(self.leaks.active)
        began = self.leaks.live(t, self.splitter.live(t) if self.splitter.running else None)
        self._announce(began)
        cont = self.leaks.active.get("continuous")
        if cont and cont.certain and self.entry.options.get(CONF_CLOSE_VALVE) and self._valve_closed_for != cont.since:
            self._valve_closed_for = cont.since
            self.hass.async_create_task(self._close_valve(cont))
        if began or set(self.leaks.active) != before or self.splitter.running:
            self.changed()

    @callback
    def _nightly(self, now: dt.datetime) -> None:
        self.book.prune(now.timestamp())
        recent = {r.id: r.fixture for r in self.book.records if r.start >= now.timestamp() - CHECK_DAYS * 86400}
        if marked := mark_refills(self.book, self.settings):  # (a leak's top-ups, an alert lost to a restart's too)
            _LOGGER.info("Flowprint marked %d uses as a leaking toilet's top-ups", marked)
        self.regroup()
        found = self.check(moved_share(self.book, recent))
        self.retune(found)

    def retune(self, found: list[Finding]) -> list[Tuned]:
        """After the check: a change tuned last night followed by a new problem is put back; else the numbers are
        proposed again, tried on a copy, and kept if no check is worse (engine.tune)."""
        now = dt_util.utcnow()
        log = self.tuning.setdefault("log", [])
        new_problem = any(f.severity == "problem" for f in found) and self.health.get("new_problems")
        changed = self.tuning.get("changed")
        recent = changed is not None and now - dt.datetime.fromisoformat(changed) < dt.timedelta(hours=30)
        if new_problem and recent and self.tuning.get("previous") is not None:  # (last night's change: put it back)
            prev = self.tuning["previous"]
            self.tuning["fills"] = prev.get("fills", {}) if "fills" in prev or "refills" in prev else prev
            self.tuning["refills"] = prev.get("refills", {}) if "refills" in prev else self.tuning.get("refills", {})
            self.tuning["previous"] = None
            self.hints.fill_profiles = _profiles(self.tuning["fills"])
            self._apply_refills()
            log.append({"at": now.isoformat(), "what": "put back", "why": "a new problem after the last change"})
            del log[:-20]
            self.save()
            return []
        tried = tune(self.book, self.hints.fill_profiles, now.timestamp(), meter_days=self.meter_days,
                     timezone=self.hass.config.time_zone)
        tried += tune_refills(self.book, self.settings)
        kept = [t for t in tried if t.kept]
        if kept:
            self.tuning["previous"] = {"fills": dict(self.tuning["fills"]), "refills": dict(self.tuning.get("refills", {}))}
            for t in kept:
                if t.what.startswith("fills "):
                    self.tuning["fills"][t.what.removeprefix("fills ")] = [list(t.after[0]), list(t.after[1])]
                else:  # "refills <setting>"
                    v = t.after
                    self.tuning.setdefault("refills", {})[t.what.removeprefix("refills ")] = list(v) if isinstance(v, tuple) else v
            self.tuning["changed"] = now.isoformat()
            self.hints.fill_profiles = _profiles(self.tuning["fills"])
            self._apply_refills()
        for t in tried:
            log.append({"at": now.isoformat(), "what": t.what, "before": t.before, "after": t.after, "kept": t.kept,
                        "why": t.why, "numbers": t.numbers})
        del log[:-20]
        self.save()
        self.changed()
        return tried

    def check(self, moved_share: float | None = None) -> list[Finding]:
        """The self-check (engine.checks): what must stay true however Flowprint learns. A problem not there before
        is announced (a notification); every finding is on the Health sensor."""
        found = self_check(self.book, dt_util.utcnow().timestamp(), meter_days=self.meter_days,
                           moved_share=moved_share, timezone=self.hass.config.time_zone)
        before = {(f["check"], f["text"]) for f in self.health.get("findings", [])}
        self.health = {"at": dt_util.utcnow().isoformat(),
                       "findings": [{"check": f.check, "severity": f.severity, "text": f.text, "fixture_id": f.fixture,
                                     "numbers": f.numbers} for f in found]}
        new = [f for f in found if f.severity == "problem" and (f.check, f.text) not in before]
        self.health["new_problems"] = len(new)
        if new:
            persistent_notification.async_create(
                self.hass, "Flowprint's nightly check found:\n\n" + "\n".join(f"- {f.text}" for f in new)
                + "\n\nThe Flowprint Health sensor lists every finding.",
                title="Flowprint needs a look", notification_id=f"{DOMAIN}_health")
        self.save()
        self.changed()
        return found

    def regroup(self) -> None:
        kept = {f.id for f in self.kept()}
        self.book.regroup()
        self.save()
        self.changed(fixtures={f.id for f in self.kept()} != kept)

    def _announce(self, began: list[Alert]) -> None:
        for alert in began:
            self.hass.bus.async_fire(EVENT_LEAK, {
                "kind": alert.kind, "text": alert.text, "fixture_id": alert.fixture, "certain": alert.certain,
                "since": dt_util.utc_from_timestamp(alert.since).isoformat(),
            })

    async def _close_valve(self, alert: Alert) -> None:
        valve = self.entry.options.get(CONF_VALVE)
        if not valve:
            return
        domain = valve.split(".")[0]
        service = "close_valve" if domain == "valve" else "turn_off"
        _LOGGER.warning("Closing %s: %s", valve, alert.text)
        await self.hass.services.async_call(domain, service, {"entity_id": valve}, blocking=False)

    # --- the history, once ---

    async def _catch_up(self, now: float) -> None:
        """(0.2.34) After a restart: the meter's readings since the last run taken, from the recorder, as if live -- a use
        running when Home Assistant stopped ends whole, not cut at the stop -- and the hint sensors' too, so the uses
        whose humidity or hot water was still to come get it. Then the live readings held meanwhile."""
        from homeassistant.components.recorder import get_instance, history

        since = max(self._caught_to or now, now - CATCH_UP_S)
        last, back = since, []
        try:
            states = await get_instance(self.hass).async_add_executor_job(
                lambda: history.get_significant_states(
                    self.hass, dt_util.utc_from_timestamp(since - 3600), None, [self.flow_sensor, *self.hints.entity_ids],
                    significant_changes_only=False, include_start_time_state=True,
                )
            )
            for eid in self.hints.entity_ids:
                line = self.timelines.setdefault(eid, Timeline())
                for st in states.get(eid, []):
                    if isinstance(st, State):
                        line.add(st.last_changed.timestamp(), st.state)
            stopped, away = self._stopped_at, False
            for st in states.get(self.flow_sensor, []):
                if isinstance(st, State) and (t := st.last_changed.timestamp()) > since:
                    fresh = stopped is not None and t > stopped and not away  # (the first after Home Assistant stopped)
                    away = away or fresh
                    back.append((Reading(t, to_lpm(st)), False, fresh))
                    last = max(last, t)
        except Exception:  # (what it missed stays missed; the live readings go on)
            _LOGGER.exception("Couldn't read back the meter since the restart")
        held, self._catching = self._catching or [], None
        for reading, report, fresh in [*back, *(x for x in held if x[0].t > last)]:
            self._feed(reading, report, fresh)
        due, self._later_due = self._later_due, []
        by_id = {r.id: r for r in self.book.records}
        wait = max(HOT_LAG_S if self.hints.water_heater else 0, HUMID_S if self.hints.humidity else 0)
        for rid in due:
            if (rec := by_id.get(rid)) is not None:
                self._hot_pending[rid] = async_call_later(self.hass, max(5.0, rec.start + wait + 5 - now),
                                                          self._hot_later(rec))
        _LOGGER.debug("Flowprint read the meter back from %s; %d uses' later word due", since, len(due))
        self.save()
        self.changed()

    async def _read_history(self, until: float) -> None:
        """Read the recorder's history of the flow sensor and the hint sensors, as if it had been live."""
        days = self.entry.options.get(CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS)
        if "recorder" not in self.hass.config.components or not days:
            self.history_done, self.history_status = True, "skipped"
            self.save()
            return
        from homeassistant.components.recorder import get_instance, history

        self.history_status = "reading"
        self.changed()
        start = dt_util.utc_from_timestamp(until) - dt.timedelta(days=days)
        end = dt_util.utc_from_timestamp(until)
        ids = [self.flow_sensor, *self.hints.entity_ids]
        try:
            states = await get_instance(self.hass).async_add_executor_job(
                lambda: history.get_significant_states(
                    self.hass, start, end, ids, significant_changes_only=False, include_start_time_state=True,
                )
            )
        except Exception:
            _LOGGER.exception("Couldn't read the history; Flowprint starts from now")
            self.history_done, self.history_status = True, "failed"
            self.save()
            return
        lines: dict[str, Timeline] = {}
        for eid in self.hints.entity_ids:
            line = lines.setdefault(eid, Timeline())
            for st in states.get(eid, []):
                if isinstance(st, State):
                    line.add(st.last_changed.timestamp(), st.state)
        splitter, n = Splitter(shapes=self._shape_cost), 0
        for st in states.get(self.flow_sensor, []):
            if not isinstance(st, State) or st.last_changed.timestamp() >= until:
                continue
            if (run := splitter.feed(Reading(st.last_changed.timestamp(), to_lpm(st)))) is not None:
                for use in run.uses:
                    ctx = self.hints.context(use.start, lines, use.end)
                    ctx.update(self.hints.later_context(use.start, use.end, use.volume, lines,
                                                        tank_busy=self.book.tank_busy(use.start)))
                    self.book.add(use, ctx)
                    n += 1
        self.book.prune(until)
        self.history_done, self.history_status = True, "done"
        self._hints_read = self._hints_mark()
        _LOGGER.info("Flowprint read %d days of history: %d uses", days, n)
        self.regroup()

    async def _reclaim(self, until: float) -> None:
        """(0.2.38) Once, after the meters' rules changed: the last RECLAIM_DAYS' uses claimed again from the recorder's
        readings of each appliance's own meter (only its: the uses' rooms and air stay as read), then regrouped and
        checked, so the days the old rules lost are right now, not when they age out of the check."""
        if "recorder" not in self.hass.config.components:
            return
        from homeassistant.components.recorder import get_instance, history

        since = until - RECLAIM_DAYS * 86400
        meters = [m.entity_id for m in self.hints.meters]
        try:
            states = await get_instance(self.hass).async_add_executor_job(
                lambda: history.get_significant_states(
                    self.hass, dt_util.utc_from_timestamp(since - METER_WINDOW_S), dt_util.utc_from_timestamp(until),
                    meters, significant_changes_only=False, include_start_time_state=True,
                )
            )
        except Exception:  # (they keep their claims; tried again at the next start)
            _LOGGER.exception("Couldn't read the appliances' meters back; their uses keep what they had")
            return
        waiting = {*self._hot_pending, *self._later_due}
        records = [r for r in self.book.records if since <= r.start < until and r.id not in waiting]
        for meter in self.hints.meters:
            line = Timeline()
            for st in states.get(meter.entity_id, []):
                if isinstance(st, State):
                    line.add(st.last_changed.timestamp(), st.state)
            if not line.times:
                continue
            for r in records:
                if r.context.get(meter.entity_id) == "on":
                    del r.context[meter.entity_id]
            ids = meter_claims(records, line, meter.to_liters, self.book.not_claimable)
            self.book.claimed(meter.entity_id, ids)
            _LOGGER.info("%s claimed %d uses of the last %d days again", meter.entity_id, len(ids), RECLAIM_DAYS)
        self._claims_read = CLAIMS_VERSION
        self.regroup()
        self.check()

    async def _reread_hints(self, until: float) -> None:
        """The room and appliance sensors or the water heater changed: read their history again for the uses kept,
        so what they say counts now, not only for uses to come."""
        if "recorder" not in self.hass.config.components:
            return
        from homeassistant.components.recorder import get_instance, history

        records = [r for r in self.book.records if r.start < until]
        if not records:
            return
        self.history_status = "rereading"
        self.changed()
        start = dt_util.utc_from_timestamp(min(r.start for r in records) - 3600)
        end = dt_util.utc_from_timestamp(until)
        try:
            states = await get_instance(self.hass).async_add_executor_job(
                lambda: history.get_significant_states(
                    self.hass, start, end, self.hints.entity_ids, significant_changes_only=False,
                    include_start_time_state=True,
                )
            )
        except Exception:  # the old uses keep what they had
            _LOGGER.exception("Couldn't read the hint sensors' history; older uses keep what they had")
            self.history_status = "done"
            return
        lines: dict[str, Timeline] = {}
        for eid in self.hints.entity_ids:
            line = lines.setdefault(eid, Timeline())
            for st in states.get(eid, []):
                if isinstance(st, State):
                    line.add(st.last_changed.timestamp(), st.state)
        for rec in records:
            ctx = self.hints.context(rec.start, lines, rec.end)
            ctx.update(self.hints.later_context(rec.start, rec.end, rec.volume, lines, tank_busy=self.book.tank_busy(rec.start)))
            if REFILL in rec.context:  # (a leak's top-up stays one: the alert that knew it is gone)
                ctx[REFILL] = rec.context[REFILL]
            rec.context = ctx
        for meter in self.hints.meters:  # (what each appliance's own meter counted: its uses, whatever their shape)
            if (line := lines.get(meter.entity_id)) is not None:
                self.book.claimed(meter.entity_id, meter_claims(records, line, meter.to_liters, self.book.not_claimable))
                days: dict[str, float] = {}
                prev = None
                for t, state in zip(line.times, line.states):
                    try:
                        v = float(state)
                    except ValueError:
                        continue
                    if prev is not None and v > prev:
                        day = dt_util.as_local(dt_util.utc_from_timestamp(t)).date().isoformat()
                        days[day] = days.get(day, 0.0) + (v - prev) * meter.to_liters
                    prev = v
                self.meter_days[meter.entity_id] = {**days, **{d: v for d, v in self.meter_days.get(meter.entity_id, {}).items()
                                                               if d not in days}}
        self._hints_read = self._hints_mark()
        self.history_status = "done"
        _LOGGER.info("Flowprint read its hint sensors again for %d uses", len(records))
        self.regroup()


async def power_peaks(hass: HomeAssistant, days: float) -> dict[str, list[tuple[float, float]]]:
    """Every power sensor's peak (W) in each 5-minute stretch of the last days, from the recorder's statistics."""
    if "recorder" not in hass.config.components:
        return {}
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.statistics import statistics_during_period
    from homeassistant.const import UnitOfPower

    def heater(st) -> bool:  # a water heater's power follows hot water, not a machine's fills
        words = set(re.split(r"[^a-z0-9]+", f"{st.entity_id} {st.attributes.get('friendly_name', '')}".lower()))
        return {"water", "heater"} <= words

    ids = {
        st.entity_id for st in hass.states.async_all("sensor")
        if st.attributes.get("device_class") == "power" and st.attributes.get("state_class") == "measurement"
        and not heater(st) and not is_dry_machine(st.entity_id, st.attributes.get("friendly_name"))
    }
    if not ids:
        return {}
    end = dt_util.utcnow()
    start = end - dt.timedelta(days=days)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, start, end, ids, "5minute", {"power": UnitOfPower.WATT}, {"max"}
    )
    out: dict[str, list[tuple[float, float]]] = {}
    for eid, rows in stats.items():
        series = []
        for row in rows:
            start_ts, peak = row.get("start"), row.get("max")
            if start_ts is None or peak is None:
                continue
            series.append((start_ts.timestamp() if isinstance(start_ts, dt.datetime) else float(start_ts), float(peak)))
        out[eid] = series
    return out
