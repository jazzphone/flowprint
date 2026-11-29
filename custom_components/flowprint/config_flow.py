"""Setting Flowprint up, changing it, and reviewing what it found.

Setup: the flow sensor, then the rooms (suggested from areas that have water), the appliances, and the leak alerts.
Configure: review the fixtures Flowprint found, change the rooms and appliances, or the leak alerts.
"""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.util.unit_conversion import VolumeFlowRateConverter

from .const import (
    APPLIANCE_WORDS,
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
    DEFAULT_CONTINUOUS_MINUTES,
    DEFAULT_HISTORY_DAYS,
    DEFAULT_POWER_ON_ABOVE,
    DEFAULT_QUIET_FROM,
    DEFAULT_QUIET_TO,
    DOMAIN,
    NOT_ROOM_WORDS,
    POWER_WITHIN_S,
    REVIEW_PER_VISIT,
    REVIEW_SHARE,
    REVIEW_USES,
    WET_AREA_WORDS,
)
from .core import room_of
from .engine import GPM, KINDS, FixtureError

ROOM_FILTER = [
    {"domain": "binary_sensor", "device_class": ["motion", "occupancy", "presence", "door"]},
    {"domain": "light"},
]
APPLIANCE_FILTER = [
    {"domain": "binary_sensor"},
    {"domain": "sensor", "device_class": ["power", "enum"]},
    {"domain": "switch"},
]


def _suggested(value: Any) -> dict[str, Any]:
    return {"suggested_value": value}


def _words(*texts: str | None) -> set[str]:
    return {w for text in texts if text for w in re.split(r"[^a-z0-9]+", text.lower()) if w}


def suggest_rooms(hass: HomeAssistant) -> list[str]:
    """Motion and occupancy sensors and lights in areas whose names say they have water.

    Left out: a camera's, a radar's or a watch's view of a room, indicator lights, and anything of a machine's (a
    washer's drum light, its finished sensor), which say nothing about a person in the room.
    """
    out = []
    for ent in er.async_get(hass).entities.values():
        if ent.disabled or ent.domain not in ("binary_sensor", "light"):
            continue
        room = room_of(hass, ent.entity_id)
        if not room or not any(w in room.lower() for w in WET_AREA_WORDS):
            continue
        st = hass.states.get(ent.entity_id)
        words = _words(ent.entity_id, ent.name, ent.original_name, st.attributes.get("friendly_name") if st else None)
        if words & NOT_ROOM_WORDS:
            continue
        if ent.domain == "binary_sensor":
            dc = (st.attributes.get("device_class") if st else None) or ent.device_class or ent.original_device_class
            if dc not in ("motion", "occupancy"):
                continue
        out.append(ent.entity_id)
    return sorted(out)


def suggest_appliances(hass: HomeAssistant) -> list[str]:
    """Running sensors and power sensors whose names say they're a machine that uses water."""
    out = []
    for st in hass.states.async_all(("binary_sensor", "sensor")):
        if not _words(st.entity_id, st.attributes.get("friendly_name")) & APPLIANCE_WORDS:
            continue
        dc = st.attributes.get("device_class")
        if (st.domain == "sensor" and dc == "power") or (
            st.domain == "binary_sensor" and (dc in ("running", "power") or "running" in st.entity_id)
        ):
            out.append(st.entity_id)
    return sorted(out)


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

    async def async_step_rooms(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._opts[CONF_ROOMS] = user_input.get(CONF_ROOMS, [])
            return await self.async_step_appliances()
        current = self._opts.get(CONF_ROOMS)
        if current is None:
            current = suggest_rooms(self.hass)
        schema = vol.Schema({
            vol.Optional(CONF_ROOMS, description=_suggested(current)): selector.EntitySelector(
                selector.EntitySelectorConfig(filter=ROOM_FILTER, multiple=True)
            ),
        })
        return self.async_show_form(step_id="rooms", data_schema=schema)  # type: ignore[attr-defined]

    async def async_step_appliances(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            chosen = user_input.get(CONF_APPLIANCES, [])
            before = {a["entity_id"]: a for a in self._opts.get(CONF_APPLIANCES, [])}
            self._opts[CONF_APPLIANCES] = [
                before.get(eid) or {"entity_id": eid, "name": _name_of(self.hass, eid), "on_above": None,
                                    "within_s": 0.0}
                for eid in chosen
            ]
            self._pending = [eid for eid in chosen if _is_numeric(self.hass, eid)]
            return await self.async_step_appliance()
        current = [a["entity_id"] for a in self._opts.get(CONF_APPLIANCES, [])] if CONF_APPLIANCES in self._opts \
            else suggest_appliances(self.hass)
        schema = vol.Schema({
            vol.Optional(CONF_APPLIANCES, description=_suggested(current)): selector.EntitySelector(
                selector.EntitySelectorConfig(filter=APPLIANCE_FILTER, multiple=True)
            ),
        })
        return self.async_show_form(step_id="appliances", data_schema=schema)  # type: ignore[attr-defined]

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
        schema = vol.Schema({
            vol.Required("name", default=known.get("name") or _name_of(self.hass, eid)): selector.TextSelector(),
            vol.Required("on_above", default=known.get("on_above") or DEFAULT_POWER_ON_ABOVE): selector.NumberSelector(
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
        self._setup = False
        self._queue: list[str] = []
        self._done = 0

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._opts = {k: (list(v) if isinstance(v, list) else v) for k, v in self.config_entry.options.items()}
        self._opts[CONF_APPLIANCES] = [dict(a) for a in self.config_entry.options.get(CONF_APPLIANCES, [])]
        return self.async_show_menu(step_id="init", menu_options=["review", "rooms", "leaks"])

    def _finish(self) -> ConfigFlowResult:
        return self.async_create_entry(data=self._opts)

    # --- the review ---

    def _fp(self):
        return self.config_entry.runtime_data

    def _candidates(self) -> list[str]:
        fp = self._fp()
        book = fp.book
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
        return [fid for _, fid in rows[:REVIEW_PER_VISIT]]

    async def async_step_review(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        fp = self._fp()
        book = fp.book
        errors: dict[str, str] = {}
        if user_input is None:
            self._queue = self._candidates()
            self._done = 0
            if not self._queue:
                return self.async_abort(reason="nothing_to_review")
        else:
            fid = self._queue[0]
            choice = user_input.get("choice", "keep")
            try:
                if choice == "keep":
                    book.rename(fid, user_input.get("name", ""))
                    book.set_kind(fid, user_input.get("kind", book.fixtures[fid].kind))
                elif choice == "split_rooms":
                    for fx in book.split_by_room(fid):
                        book.set_kind(fx.id, user_input.get("kind", fx.kind))
                elif choice == "not_fixture":
                    book.ignore(fid)
            except FixtureError as err:
                errors["base"] = "name_taken" if "named" in str(err) else "cant_split"
            if not errors:
                self._queue.pop(0)
                self._done += 1
                fp.save()
                fp.changed(fixtures=True)
            if not self._queue:
                return self.async_create_entry(data=dict(self.config_entry.options))
        fid = self._queue[0]
        fx = book.fixtures[fid]
        suggestions = book.suggestions(fid, fp.hints)
        name = next((s.name for s in suggestions if s.name), fx.name)
        kind = "appliance" if any(s.action == "appliance" for s in suggestions) else fx.kind
        choices = ["keep", "not_fixture", "skip"]
        if any(s.action == "split_by_room" for s in suggestions):
            choices.insert(1, "split_rooms")
        schema = vol.Schema({
            vol.Required("choice", default="keep"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=choices, translation_key="review_choice")
            ),
            vol.Optional("name", default=name): selector.TextSelector(),
            vol.Required("kind", default=kind): selector.SelectSelector(
                selector.SelectSelectorConfig(options=list(KINDS), translation_key="kind")
            ),
        })
        return self.async_show_form(
            step_id="review", data_schema=schema, errors=errors,
            description_placeholders=self._describe(fid, suggestions),
        )

    def _describe(self, fid: str, suggestions) -> dict[str, str]:
        fp = self._fp()
        book = fp.book
        rs = book.uses_of(fid)
        us = self.hass.config.units.volume_unit == "gal"
        per = (lambda liters: f"{liters / GPM:.2f} gal") if us else (lambda liters: f"{liters:.1f} L")
        flow = (lambda lpm: f"{lpm / GPM:.1f} gal/min") if us else (lambda lpm: f"{lpm:.1f} L/min")
        med = lambda v: sorted(v)[len(v) // 2] if v else 0.0
        days = max(1.0, (max(r.start for r in book.records) - min(r.start for r in book.records)) / 86400) \
            if book.records else 1.0
        total = sum(r.volume for r in book.records) or 1.0
        secs = med([r.duration for r in rs])
        took = f"{secs:.0f} s" if secs < 120 else f"{secs / 60:.0f} min"
        where = ", ".join(f"{room} {share:.0%}" for room, share in book.room_shares(fid)[:3])
        return {
            "position": f"{self._done + 1} of {self._done + len(self._queue)}",
            "name": book.fixtures[fid].name,
            "uses": f"{len(rs) / days:.1f}",
            "flow": flow(med([r.flow for r in rs])),
            "took": took,
            "each": per(med([r.volume for r in rs])),
            "share": f"{sum(r.volume for r in rs) / total:.0%}",
            "rooms": where or "no room sensors said",
            "suggestion": " ".join(s.text for s in suggestions) or "Nothing more to say.",
        }
