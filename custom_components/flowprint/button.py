"""A button to clear the leak alerts."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import FlowprintConfigEntry
from .entity import FlowprintEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: FlowprintConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([ClearLeaks(entry.runtime_data)])


class ClearLeaks(FlowprintEntity, ButtonEntity):
    _attr_translation_key = "clear_leaks"

    def __init__(self, fp) -> None:
        super().__init__(fp, "clear_leaks")

    async def async_press(self) -> None:
        for kind in list(self.fp.leaks.active):
            self.fp.leaks.clear(kind)
        self.fp.changed()
