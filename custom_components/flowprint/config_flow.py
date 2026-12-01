"""Setting Flowprint up, changing it, and reviewing what it found.

Setup: the flow sensor, then the rooms (suggested from areas that have water, exhaust fans included), the appliances
and the water heater, and the leak alerts. Configure: review the fixtures Flowprint found (the sure recommendations all
at once, then the rest one by one), change the rooms and appliances (with a scan of the house's power sensors), or the
leak alerts.
"""

from __future__ import annotations

import asyncio
import math
import re
import statistics
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import VolumeFlowRateConverter
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .const import (
    APPLIANCE_WORDS,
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
    DEFAULT_POWER_ON_ABOVE,
    DEFAULT_QUIET_FROM,
    DEFAULT_QUIET_TO,
    DOMAIN,
    NOT_ROOM_WORDS,
    POWER_SCAN_DAYS,
    POWER_SCAN_MIN_USES,
    POWER_WITHIN_S,
    REVIEW_PER_VISIT,
    REVIEW_SHARE,
    REVIEW_USES,
    WET_AREA_WORDS,
)

BATH_AREA_WORDS = ("bath", "shower", "powder", "restroom", "lavatory")
from .core import is_dry_machine, is_fan, power_peaks, room_of, to_lpm
from .engine import GPM, KINDS, FixtureError, accept_sure, apply, plan_sure, recheck, recommend
from .engine.fixtures import KIND_NAMES, OTHERS, other_names
from .engine.power import scan

ROOM_FILTER = [
    {"domain": "binary_sensor", "device_class": ["motion", "occupancy", "presence", "door"]},
    {"domain": "light"},
    {"domain": "fan"},
    {"domain": "switch"},
    {"domain": "sensor", "device_class": ["humidity"]},
]
SPOT_FILTER = [
    {"domain": "binary_sensor"},
    {"domain": "sensor", "device_class": ["distance"]},
]
APPLIANCE_FILTER = [
    {"domain": "binary_sensor"},
    {"domain": "sensor", "device_class": ["power", "enum"]},
    {"domain": "switch"},
]


# TEACHING, walked through: how long to keep each kind running (s; a toilet: one flush, no countdown), how to run it,
# and how long Flowprint waits for the water to stop
TEACH_HOLD_S = {"faucet": 15, "small": 10, "shower": 45, "bath": 45, "other": 15}
TEACH_HOW = {
    "faucet": "the way you usually do, not full open",
    "small": "the way you usually do",
    "shower": "at the temperature you usually use",
    "bath": "as you would to fill it",
    "toilet": "flush it once",
    "other": "the way you usually do",
}
TEACH_OFF_WAIT_S = 600
VERIFY_PER_VISIT = 10

# Teach a fixture's "Something else": its kinds (an appliance is taught from its own kept fixture)
TEACH_OTHER = "other|"
TEACH_NEW_KINDS = ("small", "faucet", "toilet", "shower", "bath", "other")

# a kind as a person says it in a room ("Guest Bathroom: sink")
KIND_WORDS = {"faucet": "sink", "toilet": "toilet", "shower": "shower", "bath": "bath", "appliance": "water appliance"}

# what a room's screen asks, and the inventory's kind for each
INVENTORY_FIELDS = (("toilets", "toilet"), ("showers", "shower"), ("baths", "bath"), ("sinks", "faucet"),
                    ("appliances", "appliance"))


def guess_inventory(room: str) -> dict[str, int]:
    """A first guess at what a room has, from its name: the person corrects it."""
    low = room.casefold()
    if any(w in low for w in ("powder", "half bath", "half-bath", "lavatory", "wc")):
        return {"toilet": 1, "faucet": 1}
    if any(w in low for w in ("bath", "restroom", "shower")):
        return {"toilet": 1, "shower": 1, "faucet": 1}
    if "kitchen" in low:
        return {"faucet": 1, "appliance": 1}
    if any(w in low for w in ("laundry", "utility")):
        return {"appliance": 1}
    if any(w in low for w in ("bar", "pantry", "mud")):
        return {"faucet": 1}
    return {}


def _suggested(value: Any) -> dict[str, Any]:
    return {"suggested_value": value}


def _words(*texts: str | None) -> set[str]:
    return {w for text in texts if text for w in re.split(r"[^a-z0-9]+", text.lower()) if w}


def suggest_rooms(hass: HomeAssistant) -> list[str]:
    """Motion and occupancy sensors, lights and exhaust fans in areas whose names say they have water, and the
    humidity sensors of bathrooms.

    Left out: a camera's, a radar's or a watch's view of a room, indicator lights, and anything of a machine's (a
    washer's drum light, its finished sensor), which say nothing about a person in the room. A fan's switch is left out
    when the fan itself is there.
    """
    out = []
    ents = er.async_get(hass)
    fans = {e.entity_id.split(".", 1)[1] for e in ents.entities.values() if e.domain == "fan"}
    for ent in ents.entities.values():
        if ent.disabled or ent.domain not in ("binary_sensor", "light", "fan", "switch", "sensor"):
            continue
        if ent.domain == "switch" and (not is_fan(ent.entity_id) or ent.entity_id.split(".", 1)[1] in fans):
            continue
        room = room_of(hass, ent.entity_id)
        if not room or not any(w in room.lower() for w in WET_AREA_WORDS):
            continue
        st = hass.states.get(ent.entity_id)
        words = _words(ent.entity_id, ent.name, ent.original_name, st.attributes.get("friendly_name") if st else None)
        if words & NOT_ROOM_WORDS:
            continue
        dc = (st.attributes.get("device_class") if st else None) or ent.device_class or ent.original_device_class
        if ent.domain == "binary_sensor" and dc not in ("motion", "occupancy"):
            continue
        # (a bathroom's humidity: it rises for a shower there and nowhere else)
        if ent.domain == "sensor" and (dc != "humidity" or not any(w in room.lower() for w in BATH_AREA_WORDS)):
            continue
        out.append(ent.entity_id)
    return sorted(out)


def suggest_appliances(hass: HomeAssistant) -> list[str]:
    """Running sensors and power sensors whose names say they're a machine that uses water."""
    out = []
    for st in hass.states.async_all(("binary_sensor", "sensor")):
        if not _words(st.entity_id, st.attributes.get("friendly_name")) & APPLIANCE_WORDS or is_dry_machine(
                st.entity_id, st.attributes.get("friendly_name")):
            continue
        dc = st.attributes.get("device_class")
        if (st.domain == "sensor" and dc == "power") or (
            st.domain == "binary_sensor" and (dc in ("running", "power") or "running" in st.entity_id)
        ):
            out.append(st.entity_id)
    return sorted(out)


def suggest_water_heater(hass: HomeAssistant) -> str | None:
    """A tank water heater's temperature sensor: its lower tank if it has one (cold water comes in there)."""
    best, rank = None, -1
    for st in hass.states.async_all("sensor"):
        if st.attributes.get("device_class") != "temperature":
            continue
        words = _words(st.entity_id, st.attributes.get("friendly_name"))
        if not ({"water", "heater"} <= words or "tank" in words):
            continue
        if words & {"ambient", "evaporator", "suction", "discharge", "outlet", "set", "target"}:
            continue
        r = 3 if words & {"lower", "bottom", "inlet"} else 2 if "tank" in words else 1
        if r > rank:
            best, rank = st.entity_id, r
    return best


def _name_of(hass: HomeAssistant, entity_id: str) -> str:
    st = hass.states.get(entity_id)
    name = (st.attributes.get("friendly_name") if st else None) or entity_id.split(".", 1)[-1].replace("_", " ")
    for tail in (" power", " Power", " running", " Running"):
        name = name.removesuffix(tail)
    return name.strip() or entity_id


def _is_numeric(hass: HomeAssistant, entity_id: str) -> bool:
    st = hass.states.get(entity_id)
    if st is None or entity_id.split(".")[0] != "sensor":
        return False
    try:
        float(st.state)
    except ValueError:
        return st.attributes.get("device_class") == "power"
    return True


class _Steps:
    """The steps setup and Configure share: rooms, appliances (one power sensor at a time) and leak alerts."""

    hass: HomeAssistant
    _opts: dict[str, Any]
    _pending: list[str]
    _setup: bool
    _found: dict[str, Any]  # the power scan's matches: entity id -> (fixture name, share, watts)

    async def async_step_rooms(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._opts[CONF_ROOMS] = user_input.get(CONF_ROOMS, [])
            # WHAT'S IN EACH ROOM: one screen per room the sensors are in
            self._inv_rooms = sorted({r for eid in self._opts[CONF_ROOMS] if (r := room_of(self.hass, eid))})
            said = dict(self._opts.get(CONF_INVENTORY) or {})
            self._opts[CONF_INVENTORY] = {r: said[r] for r in self._inv_rooms if r in said}
            return await self.async_step_room()
        current = self._opts.get(CONF_ROOMS)
        if current is None:
            current = suggest_rooms(self.hass)
        schema = vol.Schema({
            vol.Optional(CONF_ROOMS, description=_suggested(current)): selector.EntitySelector(
                selector.EntitySelectorConfig(filter=ROOM_FILTER, multiple=True)
            ),
        })
        return self.async_show_form(step_id="rooms", data_schema=schema)  # type: ignore[attr-defined]

    async def async_step_room(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """What one room has: its toilets, showers, baths, sinks and water appliances. Flowprint never credits, names or
        splits a fixture into a room that has none of its kind, and says what it hasn't found yet."""
        if user_input is not None:
            room = self._inv_rooms.pop(0)
            said = {k: int(user_input.get(f, 0)) for f, k in INVENTORY_FIELDS}
            if others := other_names(user_input.get(OTHERS, "")):
                said[OTHERS] = others
            self._opts[CONF_INVENTORY][room] = said
        if not getattr(self, "_inv_rooms", None):
            return await self.async_step_appliances()
        room = self._inv_rooms[0]
        said = self._opts[CONF_INVENTORY]
        have = said[room] if room in said else guess_inventory(room)
        number = selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=6, step=1, mode=selector.NumberSelectorMode.BOX))
        fields: dict[Any, Any] = {vol.Required(f, default=have.get(k, 0)): number for f, k in INVENTORY_FIELDS}
        # (its other water fixtures by name: a fridge's dispenser, an ice maker, a pot filler)
        fields[vol.Optional(OTHERS, description={"suggested_value": ", ".join(other_names(have.get(OTHERS)))})] = (
            selector.TextSelector())
        schema = vol.Schema(fields)
        return self.async_show_form(step_id="room", data_schema=schema,  # type: ignore[attr-defined]
                                    description_placeholders={"room": room})

    async def _scan(self) -> None:
        """Configure only, once Flowprint knows enough uses: which power sensors follow a fixture."""
        self._found = {}
        fp = getattr(getattr(self, "config_entry", None), "runtime_data", None)
        if fp is None or len(fp.book.records) < POWER_SCAN_MIN_USES:
            return
        peaks = await power_peaks(self.hass, POWER_SCAN_DAYS)
        for m in scan(fp.book, peaks):
            fx = fp.book.fixtures.get(m.fixture_id)
            self._found[m.entity_id] = (fx.name if fx else m.fixture_id, m.share, m.on_above)

    async def async_step_appliances(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            chosen = user_input.get(CONF_APPLIANCES, [])
            before = {a["entity_id"]: a for a in self._opts.get(CONF_APPLIANCES, [])}
            self._opts[CONF_APPLIANCES] = [
                before.get(eid) or {"entity_id": eid, "name": _name_of(self.hass, eid), "on_above": None,
                                    "within_s": 0.0}
                for eid in chosen
            ]
            self._opts[CONF_WATER_HEATER] = user_input.get(CONF_WATER_HEATER) or None
            self._pending = [eid for eid in chosen if _is_numeric(self.hass, eid)]
            return await self.async_step_appliance()
        if not self._setup:
            await self._scan()
        current = [a["entity_id"] for a in self._opts.get(CONF_APPLIANCES, [])] if CONF_APPLIANCES in self._opts \
            else suggest_appliances(self.hass)
        current = current + [eid for eid in self._found if eid not in current]
        heater = self._opts.get(CONF_WATER_HEATER) if CONF_WATER_HEATER in self._opts else suggest_water_heater(self.hass)
        found = "\n".join(
            f"- {_name_of(self.hass, eid)} ({eid}) runs with {share:.0%} of {name}'s uses"
            for eid, (name, share, _) in self._found.items()
        )
        schema = vol.Schema({
            vol.Optional(CONF_APPLIANCES, description=_suggested(current)): selector.EntitySelector(
                selector.EntitySelectorConfig(filter=APPLIANCE_FILTER, multiple=True)
            ),
            vol.Optional(CONF_WATER_HEATER, description=_suggested(heater)): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
        })
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="appliances", data_schema=schema,
            description_placeholders={"found": found or "Nothing yet: Flowprint scans your power sensors once it "
                                                       "has a few days of water uses."},
        )

    async def async_step_appliance(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A power sensor's name and the watts above which its machine counts as running."""
        if user_input is not None:
            eid = self._pending.pop(0)
            for a in self._opts[CONF_APPLIANCES]:
                if a["entity_id"] == eid:
                    a["name"] = user_input.get("name") or _name_of(self.hass, eid)
                    a["on_above"] = float(user_input["on_above"])
                    a["within_s"] = POWER_WITHIN_S
        if not self._pending:
            return await self.async_step_leaks()
        eid = self._pending[0]
        known = next(a for a in self._opts[CONF_APPLIANCES] if a["entity_id"] == eid)
        found = getattr(self, "_found", {}).get(eid)
        watts = known.get("on_above") or (found[2] if found else DEFAULT_POWER_ON_ABOVE)
        schema = vol.Schema({
            vol.Required("name", default=known.get("name") or _name_of(self.hass, eid)): selector.TextSelector(),
            vol.Required("on_above", default=watts): selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=5000, step=1, mode=selector.NumberSelectorMode.BOX,
                                              unit_of_measurement="W")
            ),
        })
        st = self.hass.states.get(eid)
        now = f"{st.state} {st.attributes.get('unit_of_measurement', '')}".strip() if st else "unknown"
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="appliance", data_schema=schema, description_placeholders={"entity": eid, "now": now},
        )

    async def async_step_leaks(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            for key in (CONF_AWAY_ENTITY, CONF_VALVE):
                self._opts[key] = user_input.get(key) or None
            self._opts[CONF_QUIET_FROM] = int(user_input[CONF_QUIET_FROM])
            self._opts[CONF_QUIET_TO] = int(user_input[CONF_QUIET_TO])
            self._opts[CONF_CONTINUOUS_MINUTES] = int(user_input[CONF_CONTINUOUS_MINUTES])
            self._opts[CONF_CLOSE_VALVE] = bool(user_input.get(CONF_CLOSE_VALVE)) and bool(self._opts[CONF_VALVE])
            if self._setup:
                self._opts[CONF_HISTORY_DAYS] = int(user_input.get(CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS))
            return self._finish()
        o = self._opts
        hour = selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=23, step=1,
                                                                     mode=selector.NumberSelectorMode.BOX))
        fields: dict[Any, Any] = {
            vol.Required(CONF_QUIET_FROM, default=o.get(CONF_QUIET_FROM, DEFAULT_QUIET_FROM)): hour,
            vol.Required(CONF_QUIET_TO, default=o.get(CONF_QUIET_TO, DEFAULT_QUIET_TO)): hour,
            vol.Optional(CONF_AWAY_ENTITY, description=_suggested(o.get(CONF_AWAY_ENTITY))): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["zone", "alarm_control_panel", "input_boolean", "binary_sensor",
                                                      "group", "person"])
            ),
            vol.Required(CONF_CONTINUOUS_MINUTES,
                         default=o.get(CONF_CONTINUOUS_MINUTES, DEFAULT_CONTINUOUS_MINUTES)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=10, max=720, step=5, mode=selector.NumberSelectorMode.BOX,
                                              unit_of_measurement="min")
            ),
            vol.Optional(CONF_VALVE, description=_suggested(o.get(CONF_VALVE))): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=["valve", "switch"])
            ),
            vol.Optional(CONF_CLOSE_VALVE, default=bool(o.get(CONF_CLOSE_VALVE))): selector.BooleanSelector(),
        }
        if self._setup:
            fields[vol.Required(CONF_HISTORY_DAYS, default=DEFAULT_HISTORY_DAYS)] = selector.NumberSelector(
                selector.NumberSelectorConfig(min=0, max=60, step=1, mode=selector.NumberSelectorMode.BOX,
                                              unit_of_measurement="days")
            )
        return self.async_show_form(step_id="leaks", data_schema=vol.Schema(fields))  # type: ignore[attr-defined]

    def _finish(self) -> ConfigFlowResult:
        raise NotImplementedError


class FlowprintConfigFlow(_Steps, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._opts: dict[str, Any] = {}
        self._data: dict[str, Any] = {}
        self._pending: list[str] = []
        self._found = {}
        self._setup = True

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return FlowprintOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            eid = user_input[CONF_FLOW_SENSOR]
            st = self.hass.states.get(eid)
            unit = st.attributes.get("unit_of_measurement") if st else None
            if st is None:
                errors[CONF_FLOW_SENSOR] = "no_state"
            elif unit not in VolumeFlowRateConverter.VALID_UNITS:
                errors[CONF_FLOW_SENSOR] = "not_flow"
            else:
                self._data = {CONF_FLOW_SENSOR: eid}
                return await self.async_step_rooms()
        schema = vol.Schema({
            vol.Required(CONF_FLOW_SENSOR): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="volume_flow_rate")
            ),
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    def _finish(self) -> ConfigFlowResult:
        return self.async_create_entry(title="Flowprint", data=self._data, options=self._opts)


class FlowprintOptionsFlow(_Steps, OptionsFlow):
    def __init__(self) -> None:
        self._opts: dict[str, Any] = {}
        self._pending: list[str] = []
        self._found = {}
        self._setup = False
        self._queue: list[str] = []
        self._done = 0
        self._accepted = 0

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._opts = {k: (list(v) if isinstance(v, list) else v) for k, v in self.config_entry.options.items()}
        self._opts[CONF_APPLIANCES] = [dict(a) for a in self.config_entry.options.get(CONF_APPLIANCES, [])]
        return self.async_show_menu(step_id="init",
                                    menu_options=["review", "verify", "check_kept", "teach", "rooms", "spots", "leaks"])

    def _finish(self) -> ConfigFlowResult:
        return self.async_create_entry(data=self._opts)

    # --- the review ---

    def _fp(self):
        return self.config_entry.runtime_data

    def _candidates(self) -> list[str]:
        book = self._fp().book
        total = sum(r.volume for r in book.records) or 1.0
        rows = []
        for f in book.fixtures.values():
            if f.confirmed or f.ignored:
                continue
            rs = book.uses_of(f.id)
            share = sum(r.volume for r in rs) / total
            if share >= REVIEW_SHARE or len(rs) >= REVIEW_USES:
                rows.append((share, f.id))
        rows.sort(reverse=True)
        return [fid for _, fid in rows]

    def _not_found(self) -> str:
        """What a room was said to have that no kept fixture is yet, for a screen: a line per room."""
        rows: dict[str, list[str]] = {}
        for item in self._fp().book.not_found():
            word = item["name"][len(item["room"]) + 1:] if item.get("name") else KIND_WORDS.get(item["kind"], item["kind"])
            rows.setdefault(item["room"], []).append(word)
        if not rows:
            return ""
        return "\n\n**Not found yet** (Teach a fixture, from the menu):\n" + "\n".join(
            f"- {room}: {', '.join(kinds)}" for room, kinds in rows.items())

    # --- verify uses ---

    async def async_step_verify(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The uses Flowprint is least sure of, one at a time: which fixture was it? Each answer keeps the use there and
        teaches the fixture (its shape, its rooms, its times). VERIFY_PER_VISIT a visit, least sure first."""
        fp = self._fp()
        book = fp.book
        if user_input is None:
            self._vq = book.to_verify(dt_util.utcnow().timestamp(), VERIFY_PER_VISIT, skip=fp.verify_skipped)
            self._vdone = 0
            if not self._vq:
                return self.async_abort(reason="nothing_to_verify")
        else:
            rec, _ = self._vq[0]
            choice = user_input.get("choice", "skip")
            if choice == "other":
                return await self.async_step_verify_other()
            self._verified(rec, choice)
        return self._verify_next()

    async def async_step_verify_other(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Something else: any kept fixture."""
        fp = self._fp()
        if user_input is not None:
            rec, _ = self._vq[0]
            self._verified(rec, f"fid:{user_input['fixture']}")
            return self._verify_next()
        kept = sorted(fp.kept(), key=lambda f: f.name)
        schema = vol.Schema({vol.Required("fixture"): selector.SelectSelector(selector.SelectSelectorConfig(
            options=[selector.SelectOptionDict(value=f.id, label=f.name) for f in kept],
            mode=selector.SelectSelectorMode.DROPDOWN))})
        return self.async_show_form(step_id="verify_other", data_schema=schema,
                                    description_placeholders=self._verify_words(*self._vq[0]))

    def _verified(self, rec, choice: str) -> None:
        fp = self._fp()
        self._vq.pop(0)
        if choice == "skip":
            fp.verify_skipped.add(rec.id)
            return
        fid = None if choice == "none" else choice.removeprefix("fid:")
        if fid is not None and fid not in fp.book.fixtures:
            return
        fp.book.relabel(rec.id, fid)
        self._vdone += 1
        self._saved()

    def _verify_next(self) -> ConfigFlowResult:
        book = self._fp().book
        self._vq = [(r, ids) for r, ids in self._vq if any(x.id == r.id and not x.pinned for x in book.records)]
        if not self._vq:
            return self.async_abort(reason="verified", description_placeholders={"count": str(self._vdone)})
        rec, ids = self._vq[0]
        options = [selector.SelectOptionDict(value=f"fid:{ids[0]}", label=f"Yes, {book.fixtures[ids[0]].name}")]
        options += [selector.SelectOptionDict(value=f"fid:{fid}", label=book.fixtures[fid].name) for fid in ids[1:]
                    if fid in book.fixtures]
        options += [selector.SelectOptionDict(value="other", label="Something else…"),
                    selector.SelectOptionDict(value="none", label="Not a fixture (no water I know of)"),
                    selector.SelectOptionDict(value="skip", label="Not sure: skip it")]
        schema = vol.Schema({vol.Required("choice", default=options[0]["value"]): selector.SelectSelector(
            selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.LIST))})
        return self.async_show_form(step_id="verify", data_schema=schema,
                                    description_placeholders=self._verify_words(rec, ids))

    def _verify_words(self, rec, ids: list[str]) -> dict[str, str]:
        book = self._fp().book
        gal = self.hass.config.units is US_CUSTOMARY_SYSTEM
        k, unit = (1 / GPM, "gal") if gal else (1.0, "L")
        local = dt_util.as_local(dt_util.utc_from_timestamp(rec.start))
        hour = local.strftime("%I:%M %p").lstrip("0")
        secs = round(rec.duration)
        length = f"{secs} s" if secs < 120 else f"{secs // 60} min {secs % 60} s"
        where = rec.context.get("room")
        names = [book.fixtures[f].name for f in ids if f in book.fixtures]
        return {
            "position": f"{self._vdone + 1} of {self._vdone + len(self._vq)}",
            "fixture": names[0] if names else "?",
            "when": f"{local.strftime('%A, %B')} {local.day} at {hour}",
            "amount": f"{rec.volume * k:.2f} {unit} over {length}, {rec.flow * k:.2f} {unit}/min",
            "where": f" Someone was in the {where}." if where else "",
            "others": ", ".join(names[1:]) or "nothing else",
        }

    # --- spots ---

    async def async_step_spots(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A spot: a place in a room where one fixture is (the kitchen sink), and the sensors that say someone is there
        -- a camera's zone, a radar's distance. One spot a visit: name one to add it or change it; no sensors removes
        it. Water no one was at the spot for (a radar saw no one near) isn't its fixture's, when it fits another."""
        spots = [dict(sp) for sp in self._opts.get(CONF_SPOTS, [])]
        kept = sorted(self._fp().kept(), key=lambda f: f.name)
        if user_input is not None:
            name = " ".join(str(user_input.get("spot", "")).split())
            if not name:
                return self.async_show_form(step_id="spots", data_schema=self._spots_schema(spots, kept, user_input),
                                            errors={"spot": "name_needed"}, description_placeholders=self._spots_words(spots))
            sensors = list(user_input.get("sensors") or [])
            spots = [sp for sp in spots if sp["spot"].casefold() != name.casefold()]
            within, beyond = user_input.get("within"), user_input.get("beyond")
            if within and beyond and float(beyond) >= float(within):
                return self.async_show_form(step_id="spots", data_schema=self._spots_schema(spots, kept, user_input),
                                            errors={"beyond": "beyond_past_within"},
                                            description_placeholders=self._spots_words(spots))
            if sensors:
                spots.append({"spot": name, "fixture": user_input.get("fixture") or None,
                              "beyond": float(beyond) if beyond else None,
                              "within": float(within) if within else None, "sensors": sensors})
            self._opts[CONF_SPOTS] = spots
            return self._finish()
        return self.async_show_form(step_id="spots", data_schema=self._spots_schema(spots, kept, {}),
                                    description_placeholders=self._spots_words(spots))

    def _spots_schema(self, spots: list[dict], kept: list, said: dict[str, Any]) -> vol.Schema:
        first = spots[0] if spots else {}
        fixtures = [selector.SelectOptionDict(value=f.id, label=f.name) for f in kept]
        return vol.Schema({
            vol.Required("spot", description={"suggested_value": said.get("spot", first.get("spot"))}): selector.TextSelector(),
            vol.Optional("fixture", description={"suggested_value": said.get("fixture", first.get("fixture"))}):
                selector.SelectSelector(selector.SelectSelectorConfig(options=fixtures, mode=selector.SelectSelectorMode.DROPDOWN)),
            vol.Optional("sensors", description={"suggested_value": said.get("sensors", first.get("sensors"))}):
                selector.EntitySelector(selector.EntitySelectorConfig(filter=SPOT_FILTER, multiple=True)),
            vol.Optional("beyond", description={"suggested_value": said.get("beyond", first.get("beyond"))}):
                selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=1000, step="any",
                                                                      mode=selector.NumberSelectorMode.BOX)),
            vol.Optional("within", description={"suggested_value": said.get("within", first.get("within"))}):
                selector.NumberSelector(selector.NumberSelectorConfig(min=0, max=1000, step="any",
                                                                      mode=selector.NumberSelectorMode.BOX)),
        })

    def _spots_words(self, spots: list[dict]) -> dict[str, str]:
        book = self._fp().book
        lines = [f"- **{sp['spot']}**: {book.fixtures[sp['fixture']].name if sp.get('fixture') in book.fixtures else 'no fixture'}"
                 f", {len(sp.get('sensors', []))} sensor{'s' if len(sp.get('sensors', [])) != 1 else ''}"
                 + (f", {sp['beyond']:g} to {sp['within']:g}" if sp.get("within") and sp.get("beyond")
                    else f", within {sp['within']:g}" if sp.get("within") else "") for sp in spots]
        return {"spots": "\n".join(lines) if lines else "None yet."}

    # --- teaching ---

    async def async_step_teach(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Teach a fixture: one not found yet (a new kept fixture), a kept one, or something else, named here.
        Flowprint waits for the water."""
        fp = self._fp()
        book = fp.book
        if user_input is not None:
            pick = user_input["fixture"]
            if pick == TEACH_OTHER:
                return await self.async_step_teach_new()
            if pick.startswith("new|"):
                _, room, kind, *named = pick.split("|", 3)
                return await self._teach_new(named[0] if named else f"{room} {KIND_NAMES.get(kind, 'Fixture')}", kind)
            fx = book.fixtures[pick]
            fp.teach(dt_util.utcnow().timestamp(), pick, appliance=fx.kind == "appliance")
            return await self._walk(fx.name, fx.kind)
        options = [selector.SelectOptionDict(
            value=f"new|{i['room']}|{i['kind']}" + (f"|{i['name']}" if i.get("name") else ""),
            label=f"{i.get('name') or i['room'] + ' ' + KIND_WORDS.get(i['kind'], i['kind'])} (not found yet)")
            for i in book.not_found()]
        options += [selector.SelectOptionDict(value=f.id, label=f.name) for f in sorted(fp.kept(), key=lambda f: f.name)]
        options.append(selector.SelectOptionDict(value=TEACH_OTHER, label="Something else…"))
        schema = vol.Schema({vol.Required("fixture", default=options[0]["value"]): selector.SelectSelector(
            selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.DROPDOWN))})
        return self.async_show_form(step_id="teach", data_schema=schema)

    async def async_step_teach_new(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Something else: a fixture Flowprint has no name for yet (a fridge's dispenser), in a room, of a kind."""
        rooms = self._rooms()
        if user_input is not None:
            name = " ".join(str(user_input.get("name", "")).split())
            room = user_input.get("room") or ""
            if not name:
                return self.async_show_form(step_id="teach_new", data_schema=self._teach_new_schema(rooms, user_input),
                                            errors={"name": "name_needed"})
            if room and not name.casefold().startswith(room.casefold() + " "):
                name = f"{room} {name}"
            return await self._teach_new(name, user_input.get("kind") or "small")
        return self.async_show_form(step_id="teach_new", data_schema=self._teach_new_schema(rooms, {}))

    def _rooms(self) -> list[str]:
        """The rooms Flowprint knows: those whose sensors it reads, and those whose contents were said."""
        opts = self.config_entry.options
        found = {r for eid in opts.get(CONF_ROOMS, []) if (r := room_of(self.hass, eid))}
        return sorted(found | set(opts.get(CONF_INVENTORY) or {}))

    def _teach_new_schema(self, rooms: list[str], said: dict[str, Any]) -> vol.Schema:
        fields: dict[Any, Any] = {}
        if rooms:
            fields[vol.Optional("room", description={"suggested_value": said.get("room")})] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=rooms, mode=selector.SelectSelectorMode.DROPDOWN))
        fields[vol.Required("name", description={"suggested_value": said.get("name")})] = selector.TextSelector()
        fields[vol.Required("kind", default=said.get("kind", "small"))] = selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(TEACH_NEW_KINDS), translation_key="kind",
                                          mode=selector.SelectSelectorMode.DROPDOWN))
        return vol.Schema(fields)

    async def _teach_new(self, name: str, kind: str) -> ConfigFlowResult:
        self._fp().teach(dt_util.utcnow().timestamp(), name=name, kind=kind)
        return await self._walk(name, kind)

    async def _walk(self, what: str, kind: str) -> ConfigFlowResult:
        if kind == "appliance":  # its fills come for an hour or more: no walk-through
            return self.async_abort(reason="teaching_appliance", description_placeholders={"what": what})
        self._tw = {"what": what, "kind": kind, "hold": TEACH_HOLD_S.get(kind), "start": None}
        self._task = None
        return await self.async_step_teach_on()

    # THE WALK-THROUGH: turn it on (Flowprint watches for the water), keep it running (a countdown), turn it off, and
    # what it learned. Each is a progress screen that moves on by itself.

    def _reading(self) -> str:
        """The water flowing now, as the meter reads it, in the house's units: "0.6 gal/min"."""
        fp = self._fp()
        st = self.hass.states.get(fp.flow_sensor)
        lpm = (to_lpm(st) or 0.0) if st is not None else 0.0
        gal = self.hass.config.units is US_CUSTOMARY_SYSTEM
        return f"{lpm / GPM:.1f} gal/min" if gal else f"{lpm:.1f} L/min"

    def _tick(self, step: str, action: str, placeholders: dict[str, str]) -> ConfigFlowResult:
        """A progress screen that shows itself again each second, the countdown and the meter's reading moved on. Its
        one-second task ends; Home Assistant calls the step again; it shows itself again with a new task and the new
        words, and Home Assistant tells the page they changed. (Not a "done" back to the same step: that changes no
        step, so the page is never told, and it stays on its first frame -- the house, 2026-11-29.)"""
        if self._task is None or self._task.done():  # (a background task: nothing waits for the ticks to stop)
            self._task = self.hass.async_create_background_task(asyncio.sleep(1), "flowprint teach tick")
        return self.async_show_progress(step_id=step, progress_action=action, progress_task=self._task,
                                        description_placeholders={**placeholders, "reading": self._reading()})

    async def async_step_teach_on(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Turn it on now: Flowprint waits up to 2 minutes for the water."""
        if getattr(self.config_entry, "runtime_data", None) is None:
            return self.async_abort(reason="teach_nothing", description_placeholders={"what": self._tw["what"]})
        fp = self._fp()
        began = fp.teach_started(dt_util.utcnow().timestamp())
        if began is not None:  # the water rose: the countdown starts from when it did
            self._task = None
            self._tw["start"] = began
            return self.async_show_progress_done(next_step_id="teach_hold" if self._tw["hold"] else "teach_off")
        if fp.teaching is None or dt_util.utcnow().timestamp() > fp.teaching["until"]:  # the 2 minutes ran out
            self._task = None
            return self.async_show_progress_done(next_step_id="teach_done")
        return self._tick("teach_on", "teach_on",
                          {"what": self._tw["what"], "how": TEACH_HOW.get(self._tw["kind"], TEACH_HOW["faucet"])})

    async def async_step_teach_hold(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Keep it running: a countdown, a second at a time, with the meter's reading."""
        if getattr(self.config_entry, "runtime_data", None) is None:
            return self.async_abort(reason="teach_nothing", description_placeholders={"what": self._tw["what"]})
        fp = self._fp()
        left = self._tw["hold"] - (dt_util.utcnow().timestamp() - self._tw["start"])
        if left <= 0 or fp.teaching is None or not fp.splitter.running:
            self._task = None
            return self.async_show_progress_done(next_step_id="teach_off")
        self.async_update_progress(min(1.0, max(0.0, 1 - left / self._tw["hold"])))
        return self._tick("teach_hold", "teach_hold", {"what": self._tw["what"], "seconds": str(max(1, math.ceil(left)))})

    async def async_step_teach_off(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Turn it off now (or, a toilet: let it refill): Flowprint learns the use when the water stops."""
        if getattr(self.config_entry, "runtime_data", None) is None:
            return self.async_abort(reason="teach_nothing", description_placeholders={"what": self._tw["what"]})
        fp = self._fp()
        self._tw.setdefault("off_since", dt_util.utcnow().timestamp())
        if fp.teaching is None or dt_util.utcnow().timestamp() - self._tw["off_since"] > TEACH_OFF_WAIT_S:
            self._task = None
            return self.async_show_progress_done(next_step_id="teach_done")
        return self._tick("teach_off", "teach_flush" if self._tw["kind"] == "toilet" else "teach_off", {"what": self._tw["what"]})

    async def async_step_teach_done(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """What it learned (its flow and how long it ran), and was that you: keep it, or forget it (someone else's
        water). Or why it learned nothing."""
        fp = self._fp()
        if user_input is not None:
            if user_input.get("choice") == "forget":
                fp.forget_lesson()
                return self.async_abort(reason="teach_forgotten", description_placeholders={"what": self._tw["what"]})
            if user_input.get("choice") == "same":
                try:
                    one = fp.lesson_same()
                except FixtureError:
                    return self.async_abort(reason="taught_kept", description_placeholders={"what": self._tw["what"]})
                return self.async_abort(reason="taught_same", description_placeholders={"what": one})
            return self.async_abort(reason="taught_kept", description_placeholders={"what": self._tw["what"]})
        if fp.teaching is not None:  # nothing ran (or it never stopped): stop waiting
            fp.stop_teaching(dt_util.utcnow().timestamp())
        last = fp.last_taught or {}
        if not last.get("uses"):
            return self.async_abort(reason="teach_nothing", description_placeholders={"what": self._tw["what"]})
        gal = self.hass.config.units is US_CUSTOMARY_SYSTEM
        flow = (last.get("flow_lpm") or 0) / (GPM if gal else 1)
        what = self._tw["what"] = last.get("fixture") or self._tw["what"]
        like = (last.get("like") or {}).get("fixture")
        choices = [selector.SelectOptionDict(value="keep", label="Me: keep it" + (f", apart from {like}" if like else ""))]
        if like:
            choices.append(selector.SelectOptionDict(value="same", label=f"Me, and it's the same as {like}: make them one"))
        choices.append(selector.SelectOptionDict(value="forget", label="Not me: forget it"))
        schema = vol.Schema({vol.Required("choice", default="keep"): selector.SelectSelector(
            selector.SelectSelectorConfig(options=choices, mode=selector.SelectSelectorMode.LIST))})
        notes = "" if last.get("clean") else " Something else ran at the same time: Flowprint learned the larger of the two."
        if last.get("adopted"):
            notes += f"\n\nFlowprint had already seen **{last['adopted']} uses** like it, unnamed: they're {what}'s now."
        if like:
            notes += (f"\n\nIt runs like **{like}**, so water alone won't tell the two apart: a use that could be"
                      f" either goes to {like}, the one used more, until you've said a few were {what} (on Running"
                      f" now, as they run). Keep them apart if they're two fixtures; if {what} is really {like}, make"
                      " them one.")
        return self.async_show_form(step_id="teach_done", data_schema=schema, description_placeholders={
            "what": what, "flow": f"{flow:.1f} {'gal' if gal else 'L'}/min", "seconds": str(last.get("seconds", 0)),
            "alone": notes})

    def _saved(self) -> None:
        fp = self._fp()
        fp.save()
        fp.changed(fixtures=True)

    async def async_step_review(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """First the sure recommendations, all at once; then the rest, one by one."""
        fp = self._fp()
        if user_input is not None:
            if user_input.get("choice") == "accept_all":
                self._accepted = len(accept_sure(fp.book, fp.hints, self._candidates()))
                self._saved()
            self._queue = self._candidates()[:REVIEW_PER_VISIT]
            self._done = 0
            return await self.async_step_review_one()
        candidates = self._candidates()
        if not candidates:
            return self.async_abort(reason="nothing_to_review", description_placeholders={"not_found": self._not_found()})
        sure = plan_sure(fp.book, fp.hints, candidates)  # in the order they'll be done, each after the ones before
        if not sure:
            self._queue = candidates[:REVIEW_PER_VISIT]
            self._done = 0
            return await self.async_step_review_one()
        schema = vol.Schema({
            vol.Required("choice", default="accept_all"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=["accept_all", "one_by_one"], translation_key="review_start")
            ),
        })
        return self.async_show_form(
            step_id="review", data_schema=schema,
            description_placeholders={
                "count": str(len(sure)), "others": str(len(candidates) - len(sure)),
                "sure": "\n".join(f"- {name}: {rec.text}" for name, rec in sure),
                "not_found": self._not_found(),
            },
        )

    async def async_step_review_one(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        fp = self._fp()
        book = fp.book
        errors: dict[str, str] = {}
        self._queue = [fid for fid in self._queue if fid in book.fixtures and not book.fixtures[fid].confirmed
                       and not book.fixtures[fid].ignored]
        if user_input is not None and self._queue:
            fid = self._queue[0]
            rec = recommend(book, fid, fp.hints)
            choice = user_input.get("choice", "accept")
            name, kind = user_input.get("name") or None, user_input.get("kind") or None
            try:
                if choice == "accept":
                    apply(book, rec, name=name if rec.action in ("keep", "appliance") else None, kind=kind)
                elif choice == "keep_as":
                    book.rename(fid, name or rec.names[0])
                    book.set_kind(fid, kind or rec.kind)
                elif choice == "not_fixture":
                    book.ignore(fid)
            except FixtureError as err:
                errors["base"] = "name_taken" if "named" in str(err) else "cant_do"
            if not errors:
                self._queue.pop(0)
                self._done += 1
                if choice != "skip":
                    self._saved()
        self._queue = [fid for fid in self._queue if fid in book.fixtures and not book.fixtures[fid].confirmed
                       and not book.fixtures[fid].ignored]
        if not self._queue:
            return self.async_create_entry(data=dict(self.config_entry.options))
        fid = self._queue[0]
        rec = recommend(book, fid, fp.hints)
        schema = vol.Schema({
            vol.Required("choice", default="accept"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=["accept", "keep_as", "not_fixture", "skip"],
                                              translation_key="review_choice")
            ),
            vol.Optional("name", default=rec.names[0]): selector.TextSelector(),
            vol.Required("kind", default=rec.kind): selector.SelectSelector(
                selector.SelectSelectorConfig(options=list(KINDS), translation_key="kind")
            ),
        })
        return self.async_show_form(
            step_id="review_one", data_schema=schema, errors=errors,
            description_placeholders=self._describe(fid, rec),
        )

    def _describe(self, fid: str, rec) -> dict[str, str]:
        book = self._fp().book
        rs = book.uses_of(fid)
        us = self.hass.config.units.volume_unit == "gal"
        per = (lambda liters: f"{liters / GPM:.2f} gal") if us else (lambda liters: f"{liters:.1f} L")
        flow = (lambda lpm: f"{lpm / GPM:.1f} gal/min") if us else (lambda lpm: f"{lpm:.1f} L/min")
        days = max(1.0, (max(r.start for r in book.records) - min(r.start for r in book.records)) / 86400) \
            if book.records else 1.0
        total = sum(r.volume for r in book.records) or 1.0
        secs = statistics.median(r.duration for r in rs) if rs else 0.0
        took = f"{secs:.0f} s" if secs < 120 else f"{secs / 60:.0f} min"
        return {
            "position": f"{self._done + 1} of {self._done + len(self._queue)}",
            "accepted": f"Accepted {self._accepted} sure recommendations. " if self._accepted else "",
            "name": book.fixtures[fid].name,
            "kind": KIND_NAMES.get(rec.kind, "Fixture"),
            "uses": f"{len(rs) / days:.1f}",
            "flow": flow(statistics.median(r.flow for r in rs)) if rs else "?",
            "took": took,
            "each": per(statistics.median(r.volume for r in rs)) if rs else "?",
            "share": f"{sum(r.volume for r in rs) / total:.0%}",
            "recommendation": rec.text,
            "confidence": rec.confidence,
            "reasons": "; ".join(rec.reasons) or "nothing more to go on",
        }

    # --- the kept fixtures, checked again ---

    def _kept_to_check(self) -> list[str]:
        fp = self._fp()
        kept = [f for f in fp.book.fixtures.values() if f.confirmed and not f.ignored]
        kept.sort(key=lambda f: -sum(r.volume for r in fp.book.uses_of(f.id)))
        return [f.id for f in kept if recheck(fp.book, f.id, fp.hints) is not None]

    async def async_step_check_kept(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Each kept fixture Flowprint now has something to say about, one by one."""
        fp = self._fp()
        book = fp.book
        errors: dict[str, str] = {}
        if user_input is None:
            self._queue, self._done = self._kept_to_check(), 0
            if not self._queue:
                return self.async_abort(reason="kept_all_good")
        elif self._queue:
            fid = self._queue.pop(0)
            choice = user_input.get("choice", "accept")
            rec = recheck(book, fid, fp.hints) if fid in book.fixtures else None
            try:
                if choice == "accept" and rec is not None:
                    apply(book, rec)
                elif choice == "remove" and fid in book.fixtures:
                    book.remove(fid)
            except FixtureError:
                errors["base"] = "cant_do"
            self._done += 1
            if choice != "leave":
                self._saved()
        self._queue = [fid for fid in self._queue if fid in book.fixtures and recheck(book, fid, fp.hints)]
        if not self._queue:
            return self.async_create_entry(data=dict(self.config_entry.options))
        fid = self._queue[0]
        rec = recheck(book, fid, fp.hints)
        choices = ["accept", "leave"] if rec.action == "remove" else ["accept", "leave", "remove"]
        schema = vol.Schema({
            vol.Required("choice", default="accept"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=choices, translation_key="check_choice")
            ),
        })
        rs = book.uses_of(fid)
        return self.async_show_form(
            step_id="check_kept", data_schema=schema, errors=errors,
            description_placeholders={
                "position": f"{self._done + 1} of {self._done + len(self._queue)}",
                "name": book.fixtures[fid].name, "uses": str(len(rs)),
                "recommendation": rec.text, "confidence": rec.confidence, "reasons": "; ".join(rec.reasons),
            },
        )

