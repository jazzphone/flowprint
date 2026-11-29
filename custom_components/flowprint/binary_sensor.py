"""The leak sensors, on while their check says so."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import FlowprintConfigEntry
from .const import LEAK_KINDS
from .entity import FlowprintEntity

CLASSES = {
    "continuous": BinarySensorDeviceClass.MOISTURE,
    "low_flow": BinarySensorDeviceClass.MOISTURE,
    "refills": BinarySensorDeviceClass.MOISTURE,
    "too_long": BinarySensorDeviceClass.PROBLEM,
    "unusual": BinarySensorDeviceClass.PROBLEM,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: FlowprintConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([Leak(entry.runtime_data, kind) for kind in LEAK_KINDS])


class Leak(FlowprintEntity, BinarySensorEntity):
    def __init__(self, fp, kind: str) -> None:
        super().__init__(fp, f"leak_{kind}")
        self.kind = kind
        self._attr_translation_key = f"leak_{kind}"
        self._attr_device_class = CLASSES[kind]

    @property
    def is_on(self) -> bool:
        return self.kind in self.fp.leaks.active

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        alert = self.fp.leaks.active.get(self.kind)
        if alert is None:
            return {}
        fx = self.fp.book.fixtures.get(alert.fixture) if alert.fixture else None
        return {"details": alert.text, "since": dt_util.utc_from_timestamp(alert.since).isoformat(),
                "certain": alert.certain, "fixture": fx.name if fx else None}
