"""What Flowprint's entities share: the Flowprint device, each fixture's own device, and updates when told."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, SIGNAL_UPDATE
from .core import Flowprint
from .engine.fixtures import KIND_NAMES

ROOM_FOR_AREA = 0.6  # a fixture's device is suggested for a room holding this share of its uses


def find_device(devices, identifier: tuple[str, str], entry_id: str):
    """A device by its identifier (Home Assistant 2026.10 looks devices up per config entry)."""
    if (get := getattr(devices, "async_get_device_by_identifier", None)) is not None:
        return get(identifier, entry_id)
    return devices.async_get_device(identifiers={identifier})


def main_device(fp: Flowprint) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, fp.entry.entry_id)}, name="Flowprint", manufacturer="Flowprint",
        model="Water fixtures and leaks", entry_type=DeviceEntryType.SERVICE,
    )


def fixture_device(fp: Flowprint, fid: str) -> DeviceInfo:
    fx = fp.book.fixtures[fid]
    rooms = fp.book.room_shares(fid)
    info = DeviceInfo(
        identifiers={(DOMAIN, f"{fp.entry.entry_id}_{fid}")}, name=fx.name, manufacturer="Flowprint",
        model=KIND_NAMES.get(fx.kind, "Fixture"), entry_type=DeviceEntryType.SERVICE,
        via_device=(DOMAIN, fp.entry.entry_id),
    )
    if rooms and rooms[0][1] >= ROOM_FOR_AREA:
        info["suggested_area"] = rooms[0][0]
    return info


class FlowprintEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, fp: Flowprint, key: str) -> None:
        self.fp = fp
        self._attr_unique_id = f"{fp.entry.entry_id}_{key}"
        self._attr_device_info = main_device(fp)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, f"{SIGNAL_UPDATE}_{self.fp.entry.entry_id}", self._told)
        )

    @callback
    def _told(self) -> None:
        self.async_write_ha_state()


class FixtureEntity(FlowprintEntity):
    def __init__(self, fp: Flowprint, fid: str, key: str) -> None:
        super().__init__(fp, f"{fid}_{key}")
        self.fid = fid
        self._attr_device_info = fixture_device(fp, fid)

    @property
    def available(self) -> bool:
        fx = self.fp.book.fixtures.get(self.fid)
        return fx is not None and fx.confirmed and not fx.ignored
