"""Running now: what the water running now is, as Flowprint guesses it, and the fixture a person says it is.

While water runs, its option is Flowprint's likeliest kept fixture for it (Not sure when none fits), or the one picked.
For a few minutes after the water stops, it's the use that just ended. Picking a fixture labels that use: Flowprint
keeps it there and learns its shape and its hints for the fixture. Not a fixture puts it with Other.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import FlowprintConfigEntry
from .const import SIGNAL_LIVE
from .engine import FixtureError
from .entity import FlowprintEntity

NOTHING = "Nothing running"
NOT_SURE = "Not sure"
NOT_A_FIXTURE = "Not a fixture"


async def async_setup_entry(
    hass: HomeAssistant, entry: FlowprintConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([RunningNow(entry.runtime_data)])


def _iso(t: float | None) -> str | None:
    return dt_util.utc_from_timestamp(t).isoformat() if t is not None else None


class RunningNow(FlowprintEntity, SelectEntity):
    _attr_translation_key = "running_now"
    _unrecorded_attributes = frozenset({"running", "since", "guess", "label", "use_id", "teaching", "last_taught"})

    def __init__(self, fp) -> None:
        super().__init__(fp, "running_now")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, f"{SIGNAL_LIVE}_{self.fp.entry.entry_id}", self._told)
        )

    def _kept(self) -> dict[str, str]:
        """Each kept fixture's name and id."""
        return {f.name: f.id for f in sorted(self.fp.kept(), key=lambda f: f.name)}

    def _name(self, fid: str | None) -> str:
        if fid is None:
            return NOT_A_FIXTURE
        fx = self.fp.book.fixtures.get(fid)
        return fx.name if fx is not None and fx.confirmed and not fx.ignored else NOT_SURE

    @property
    def options(self) -> list[str]:
        return [NOTHING, NOT_SURE, *self._kept(), NOT_A_FIXTURE]

    @property
    def current_option(self) -> str:
        n = self.fp.now(dt_util.utcnow().timestamp())
        if n.get("running"):
            if n.get("label") is not None:
                return self._name(n["label"]["fixture_id"])
            return self._name(n["guess"][0]) if n.get("guess") else NOT_SURE
        if (use := n.get("use")) is not None:
            if use.fixture is None:
                return NOT_A_FIXTURE if use.pinned else NOT_SURE
            return self._name(use.fixture)
        return NOTHING

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        fp = self.fp
        n = fp.now(dt_util.utcnow().timestamp())
        tc = fp.teaching
        teaching = None
        if tc is not None:
            fx = fp.book.fixtures.get(tc["fixture_id"]) if tc["fixture_id"] else None
            teaching = {"fixture_id": tc["fixture_id"], "fixture": fx.name if fx else tc.get("name"), "until": _iso(tc["until"]),
                        "appliance": not tc["once"], "uses": tc["uses"], "started": tc.get("started_at") is not None}
        return {
            "running": bool(n.get("running")),
            "since": _iso(n.get("since")),
            "guess": [{"fixture_id": fid, "fixture": fp.book.fixtures[fid].name} for fid in n.get("guess") or []],
            "label": (n.get("label") or {}).get("fixture_id") if n.get("label") else None,
            "use_id": n["use"].id if n.get("use") else None,
            "teaching": teaching,
            "last_taught": fp.last_taught,
        }

    async def async_select_option(self, option: str) -> None:
        if option in (NOTHING, NOT_SURE):
            raise ServiceValidationError("Pick the fixture it is, or Not a fixture")
        fid = None if option == NOT_A_FIXTURE else self._kept().get(option)
        if option != NOT_A_FIXTURE and fid is None:
            raise ServiceValidationError(f"No kept fixture is named {option}")
        try:
            self.fp.label_now(fid, dt_util.utcnow().timestamp())
        except FixtureError as err:
            raise ServiceValidationError(str(err)) from err

    @callback
    def _told(self) -> None:
        self.async_write_ha_state()
