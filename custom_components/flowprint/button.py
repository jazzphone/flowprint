"""Buttons: one to clear the leak alerts, and on each kept fixture, Teach: press it, then run that fixture on its own,
and Flowprint learns the use that follows as it (an appliance's fills for 90 minutes)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import FlowprintConfigEntry
from .const import DOMAIN, SIGNAL_FIXTURES
from .engine import FixtureError
from .entity import FixtureEntity, FlowprintEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: FlowprintConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    fp = entry.runtime_data
    add([ClearLeaks(fp), ForgetLesson(fp)])
    have: set[str] = set()

    @callback
    def fixtures_changed() -> None:
        kept = {f.id for f in fp.kept()}
        if new := kept - have:
            add([Teach(fp, fid) for fid in sorted(new)])
            have.update(new)
        if gone := {fid for fid in have if fid not in fp.book.fixtures}:  # merged away (its device goes with its sensors)
            ents = er.async_get(hass)
            for fid in gone:
                if eid := ents.async_get_entity_id("button", DOMAIN, f"{entry.entry_id}_{fid}_teach"):
                    ents.async_remove(eid)
            have.difference_update(gone)

    fixtures_changed()
    entry.async_on_unload(async_dispatcher_connect(hass, f"{SIGNAL_FIXTURES}_{entry.entry_id}", fixtures_changed))


class ClearLeaks(FlowprintEntity, ButtonEntity):
    _attr_translation_key = "clear_leaks"

    def __init__(self, fp) -> None:
        super().__init__(fp, "clear_leaks")

    async def async_press(self) -> None:
        for kind in list(self.fp.leaks.active):
            self.fp.leaks.clear(kind)
        self.fp.changed()


class Teach(FixtureEntity, ButtonEntity):
    _attr_translation_key = "teach"

    def __init__(self, fp, fid) -> None:
        super().__init__(fp, fid, "teach")

    async def async_press(self) -> None:
        fx = self.fp.book.fixtures.get(self.fid)
        try:
            self.fp.teach(dt_util.utcnow().timestamp(), self.fid, appliance=fx is not None and fx.kind == "appliance",
                          announce=True)
        except FixtureError as err:
            raise ServiceValidationError(str(err)) from err


class ForgetLesson(FlowprintEntity, ButtonEntity):
    """The last lesson learned someone else's water: undo it."""

    _attr_translation_key = "forget_lesson"

    def __init__(self, fp) -> None:
        super().__init__(fp, "forget_lesson")

    async def async_press(self) -> None:
        try:
            self.fp.forget_lesson()
        except FixtureError as err:
            raise ServiceValidationError(str(err)) from err
