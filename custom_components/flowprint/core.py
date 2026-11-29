"""Flowprint inside Home Assistant: the engine fed from the flow sensor and the hint sensors, kept in storage.

Everything that decides something is the engine's (engine/); this file only listens, converts, keeps and tells.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Callable
from typing import Any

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

from .const import (
    CONF_APPLIANCES,
    CONF_AWAY_ENTITY,
    CONF_CLOSE_VALVE,
    CONF_CONTINUOUS_MINUTES,
    CONF_FLOW_SENSOR,
    CONF_HISTORY_DAYS,
    CONF_QUIET_FROM,
    CONF_QUIET_TO,
    CONF_ROOMS,
    CONF_VALVE,
    CONF_WATER_HEATER,
    DEFAULT_CONTINUOUS_MINUTES,
    DEFAULT_HISTORY_DAYS,
    DEFAULT_QUIET_FROM,
    DEFAULT_QUIET_TO,
    DOMAIN,
    EVENT_LEAK,
    EVENT_USE,
    KEEP_DAYS,
    SAVE_DELAY_S,
    SIGNAL_FIXTURES,
    SIGNAL_UPDATE,
    STORE_VERSION,
    TICK_S,
    TIMELINE_KEEP_S,
)
from .engine import (
    Alert,
    ApplianceHint,
    Book,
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
from .engine.hints import FAN_AFTER_S, HOT_LAG_S, HUMID_S

_LOGGER = logging.getLogger(__name__)

AWAY_STATES = {"armed_away", "armed_vacation", "not_home", "away", "on", "0"}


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
    ]
    heater = None
    if eid := options.get(CONF_WATER_HEATER):
        st = hass.states.get(eid)
        unit = (st.attributes.get("unit_of_measurement") if st else None) or hass.config.units.temperature_unit
        heater = WaterHeaterHint(eid, fahrenheit=unit == UnitOfTemperature.FAHRENHEIT)
    return Hints(rooms=rooms, appliances=appliances, water_heater=heater, humidity=humidity)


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
        self.splitter = Splitter()
        self.leaks = LeakWatch(self.book, self.settings)
        self.timelines: dict[str, Timeline] = {}
        self.last_use: Record | None = None
        self.history_done = False
        self._hints_read: dict | None = None
        self.history_status = "waiting"
        self._unsubs: list[CALLBACK_TYPE] = []
        self._hot_pending: dict[str, CALLBACK_TYPE] = {}
        self._valve_closed_for: float | None = None
        self.listeners: list[Callable[[], None]] = []

    # --- start and stop ---

    async def async_start(self) -> None:
        data = await self.store.async_load() or {}
        if data.get("book"):
            self.book = Book.from_dict(data["book"], keep_days=KEEP_DAYS)
            self.leaks = LeakWatch(self.book, self.settings)
        self.history_done = bool(data.get("history_done"))
        self.history_status = "done" if self.history_done else "waiting"
        self._hints_read = data.get("hints")  # the hints the uses' contexts were last read with
        now = dt_util.utcnow().timestamp()
        for eid in self.hints.entity_ids:
            line = self.timelines.setdefault(eid, Timeline())
            if (st := self.hass.states.get(eid)) is not None:
                line.add(st.last_changed.timestamp(), st.state)
        if (st := self.hass.states.get(self.flow_sensor)) is not None and (flow := to_lpm(st)) is not None and flow > 0:
            self.splitter.feed(Reading(now, flow))
        self._unsubs += [
            async_track_state_change_event(self.hass, [self.flow_sensor], self._on_flow),
            async_track_state_report_event(self.hass, [self.flow_sensor], self._on_flow_report),
            async_track_time_interval(self.hass, self._tick, dt.timedelta(seconds=TICK_S)),
            async_track_time_change(self.hass, self._nightly, hour=3, minute=30, second=0),
        ]
        if self.hints.entity_ids:
            self._unsubs.append(async_track_state_change_event(self.hass, self.hints.entity_ids, self._on_hint))
        if self.history_done and self._hints_read != self.hints.to_dict() and self.book.records:
            self.entry.async_create_background_task(self.hass, self._reread_hints(now), "flowprint hints")
        elif self.history_done:
            self._hints_read = self.hints.to_dict()
        if not self.history_done:
            self.entry.async_create_background_task(self.hass, self._read_history(now), "flowprint history")

    async def async_stop(self) -> None:
        for unsub in [*self._unsubs, *self._hot_pending.values()]:
            unsub()
        self._unsubs.clear()
        self._hot_pending.clear()
        if (run := self.splitter.finish(dt_util.utcnow().timestamp())) is not None:
            self._take_run(run)
        await self.store.async_save(self._data())

    def _data(self) -> dict[str, Any]:
        return {"book": self.book.to_dict(), "history_done": self.history_done, "hints": self._hints_read}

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
        self._feed(Reading(st.last_changed.timestamp(), to_lpm(st)))

    @callback
    def _on_flow_report(self, event) -> None:
        """The same value reported again: a steady flow still flowing."""
        if (st := event.data.get("new_state")) is None:
            return
        flow = to_lpm(st)
        if flow and self.splitter.running:
            self._feed(Reading(st.last_reported.timestamp(), flow), report=True)

    def _feed(self, reading: Reading, report: bool = False) -> None:
        if report:  # keeps a steady run from looking like a lost sensor; adds no change of its own
            self.splitter.touch(reading.t)
            return
        if (run := self.splitter.feed(reading)) is not None:
            self._take_run(run)

    @callback
    def _on_hint(self, event: Event[EventStateChangedData]) -> None:
        if (st := event.data["new_state"]) is None:
            return
        line = self.timelines.setdefault(event.data["entity_id"], Timeline())
        line.add(st.last_changed.timestamp(), st.state)
        line.prune(st.last_changed.timestamp() - TIMELINE_KEEP_S)

    def _away(self) -> bool:
        eid = self.entry.options.get(CONF_AWAY_ENTITY)
        st = self.hass.states.get(eid) if eid else None
        return st is not None and st.state.lower() in AWAY_STATES

    def _take_run(self, run: Run) -> None:
        began: list[Alert] = []
        for use in run.uses:
            rec = self.book.add(use, self.hints.context(use.start, self.timelines, use.end))
            self.last_use = rec
            if self.hints.later:
                wait = max(HOT_LAG_S if self.hints.water_heater else 0, HUMID_S if self.hints.humidity else 0)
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
        began += self.leaks.live(run.end, None)
        self._announce(began)
        self.save()
        self.changed()

    def _hot_later(self, rec: Record):
        """Once the tank and the bathrooms' air have had time to show it: how hot the use was, and where humidity rose."""

        @callback
        def done(_now: dt.datetime) -> None:
            self._hot_pending.pop(rec.id, None)
            rec.context.update(self.hints.later_context(rec.start, rec.end, rec.volume, self.timelines))
            self.save()

        return done

    @callback
    def _tick(self, now: dt.datetime) -> None:
        t = now.timestamp()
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
        self.regroup()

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
        splitter, n = Splitter(), 0
        for st in states.get(self.flow_sensor, []):
            if not isinstance(st, State) or st.last_changed.timestamp() >= until:
                continue
            if (run := splitter.feed(Reading(st.last_changed.timestamp(), to_lpm(st)))) is not None:
                for use in run.uses:
                    ctx = self.hints.context(use.start, lines, use.end)
                    ctx.update(self.hints.later_context(use.start, use.end, use.volume, lines))
                    self.book.add(use, ctx)
                    n += 1
        self.book.prune(until)
        self.history_done, self.history_status = True, "done"
        self._hints_read = self.hints.to_dict()
        _LOGGER.info("Flowprint read %d days of history: %d uses", days, n)
        self.regroup()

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
            ctx.update(self.hints.later_context(rec.start, rec.end, rec.volume, lines))
            rec.context = ctx
        self._hints_read = self.hints.to_dict()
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
        and not heater(st)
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
