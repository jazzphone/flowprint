"""Sensors: each kept fixture's uses and water today and when it was last used; Other (everything not in a kept
fixture), so the kept fixtures and Other add up to all the water; the last use; what to review.

The day's counts are totals that start again at midnight (state class total, last reset the day's start), not totals
that only rise: a use regrouped into another fixture during the day lowers this one's, and Home Assistant's Energy
dashboard must take that as less water, not as a meter reset that would count the day twice."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import FlowprintConfigEntry, report
from .const import DOMAIN, REVIEW_SHARE, REVIEW_USES, SIGNAL_FIXTURES
from .engine.fixtures import KIND_NAMES
from .entity import FixtureEntity, FlowprintEntity, find_device, other_device

FIXTURE_KEYS = ("uses_today", "water_today", "last_used")


async def async_setup_entry(
    hass: HomeAssistant, entry: FlowprintConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    fp = entry.runtime_data
    add([LastUse(fp), WaterToday(fp), ToReview(fp), OtherUsesToday(fp), OtherWaterToday(fp), OtherLastUsed(fp),
         Health(fp)])
    have: set[str] = set()

    @callback
    def fixtures_changed() -> None:
        kept = {f.id for f in fp.kept()}
        new = kept - have
        if new:
            add([e for fid in sorted(new) for e in (UsesToday(fp, fid), FixtureWaterToday(fp, fid),
                                                   LastUsed(fp, fid))])
            have.update(new)
        devices = dr.async_get(hass)
        for fid in kept:  # a renamed fixture renames its device (unless a person named the device in HA)
            fx = fp.book.fixtures[fid]
            device = find_device(devices, (DOMAIN, f"{entry.entry_id}_{fid}"), entry.entry_id)
            if device and (device.name != fx.name or device.model != KIND_NAMES.get(fx.kind)):
                devices.async_update_device(device.id, name=fx.name, model=KIND_NAMES.get(fx.kind, "Fixture"))
        gone = {fid for fid in have if fid not in fp.book.fixtures}
        if gone:  # merged away: its entities and device go
            ents = er.async_get(hass)
            for fid in gone:
                for key in FIXTURE_KEYS:
                    if eid := ents.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{fid}_{key}"):
                        ents.async_remove(eid)
                if device := find_device(devices, (DOMAIN, f"{entry.entry_id}_{fid}"), entry.entry_id):
                    devices.async_remove_device(device.id)
            have.difference_update(gone)

    fixtures_changed()
    entry.async_on_unload(async_dispatcher_connect(hass, f"{SIGNAL_FIXTURES}_{entry.entry_id}", fixtures_changed))


class LastUse(FlowprintEntity, SensorEntity):
    _attr_translation_key = "last_use"
    _attr_icon = "mdi:water-check"

    def __init__(self, fp) -> None:
        super().__init__(fp, "last_use")

    @property
    def native_value(self) -> str | None:
        rec = self.fp.last_use
        if rec is None:
            return None
        fx = self.fp.book.fixtures.get(rec.fixture) if rec.fixture else None
        return fx.name if fx else "Unsorted"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rec = self.fp.last_use
        if rec is None:
            return {}
        return {
            "use_id": rec.id, "fixture_id": rec.fixture, "started": dt_util.utc_from_timestamp(rec.start).isoformat(),
            "duration_s": round(rec.duration), "flow_lpm": round(rec.flow, 2), "volume_l": round(rec.volume, 2),
            "room": rec.context.get("room"),
        }


class WaterToday(FlowprintEntity, SensorEntity):
    """All the water today, as the uses add it up (the meter's own total, split into uses)."""

    _attr_translation_key = "water_today"
    _attr_device_class = SensorDeviceClass.WATER
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_suggested_display_precision = 1

    _unrecorded_attributes = frozenset({"unit", "hours", "fixtures", "usual_day_liters"})

    def __init__(self, fp) -> None:
        super().__init__(fp, "water_today")

    @property
    def last_reset(self):
        return dt_util.start_of_local_day()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return report.today(self.fp)

    @property
    def native_value(self) -> float:
        since = self.fp.today_start()
        return round(sum(r.volume for r in self.fp.book.records if r.start >= since), 2)


class Health(FlowprintEntity, SensorEntity):
    """The nightly self-check (engine.checks): "OK", or how many things need a look; each finding in the attributes."""

    _attr_translation_key = "health"
    _attr_icon = "mdi:stethoscope"
    _unrecorded_attributes = frozenset({"findings", "checked", "tuned", "tuned_at", "tuning_log"})

    def __init__(self, fp) -> None:
        super().__init__(fp, "health")

    @property
    def native_value(self) -> str:
        found = self.fp.health.get("findings", [])
        if not found:
            return "OK" if self.fp.health.get("at") else "Not checked yet"
        problems = sum(1 for f in found if f["severity"] == "problem")
        return f"{problems} problem{'s' if problems != 1 else ''}" if problems else f"{len(found)} to watch"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        t = self.fp.tuning
        return {"checked": self.fp.health.get("at"), "findings": self.fp.health.get("findings", []),
                "tuned": {**t.get("fills", {}), **{f"refills {k}": v for k, v in (t.get("refills") or {}).items()}},
                "tuned_at": t.get("changed"), "tuning_log": t.get("log", [])[-5:]}


class ToReview(FlowprintEntity, SensorEntity):
    """How many fixtures Flowprint found that no one has named yet (Settings → Flowprint → Configure → Review)."""

    _attr_translation_key = "to_review"
    _attr_icon = "mdi:clipboard-check-outline"

    def __init__(self, fp) -> None:
        super().__init__(fp, "to_review")

    def _candidates(self) -> list:
        book = self.fp.book
        total = sum(r.volume for r in book.records) or 1.0
        out = []
        for f in book.fixtures.values():
            if f.confirmed or f.ignored:
                continue
            rs = book.uses_of(f.id)
            if sum(r.volume for r in rs) / total >= REVIEW_SHARE or len(rs) >= REVIEW_USES:
                out.append(f.name)
        return out

    @property
    def native_value(self) -> int:
        return len(self._candidates())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # (not_found: what a room was said to have that no kept fixture is yet -- a sink, a toilet: one to Teach)
        return {"fixtures": self._candidates(), "history": self.fp.history_status,
                "kept": [f.name for f in self.fp.kept()], "not_found": self.fp.book.not_found()}


class UsesToday(FixtureEntity, SensorEntity):
    _attr_translation_key = "uses_today"
    _attr_icon = "mdi:counter"
    _attr_state_class = SensorStateClass.TOTAL

    @property
    def last_reset(self):
        return dt_util.start_of_local_day()

    def __init__(self, fp, fid) -> None:
        super().__init__(fp, fid, "uses_today")

    @property
    def native_value(self) -> int:
        return len(self.fp.book.uses_of(self.fid, self.fp.today_start()))


class FixtureWaterToday(FixtureEntity, SensorEntity):
    _attr_translation_key = "water_today"
    _attr_device_class = SensorDeviceClass.WATER
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_suggested_display_precision = 1

    _unrecorded_attributes = frozenset({"unit", "fixture_id", "kind", "room", "week", "usual", "recent", "uses_today"})

    def __init__(self, fp, fid) -> None:
        super().__init__(fp, fid, "water_today")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return report.fixture(self.fp, self.fid) if self.fid in self.fp.book.fixtures else {}

    @property
    def last_reset(self):
        return dt_util.start_of_local_day()

    @property
    def native_value(self) -> float:
        return round(sum(r.volume for r in self.fp.book.uses_of(self.fid, self.fp.today_start())), 2)


class LastUsed(FixtureEntity, SensorEntity):
    _attr_translation_key = "last_used"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, fp, fid) -> None:
        super().__init__(fp, fid, "last_used")

    @property
    def native_value(self):
        rs = self.fp.book.uses_of(self.fid)
        return dt_util.utc_from_timestamp(max(r.start for r in rs)) if rs else None


class _Other(FlowprintEntity):
    """Everything not in a kept fixture: candidates, uses unsorted, fixtures said not to be one."""

    def __init__(self, fp, key: str) -> None:
        super().__init__(fp, f"other_{key}")
        self._attr_device_info = other_device(fp)

    def _uses(self, since: float = 0.0) -> list:
        kept = {f.id for f in self.fp.kept()}
        return [r for r in self.fp.book.records if r.fixture not in kept and r.start >= since]


class OtherUsesToday(_Other, SensorEntity):
    _attr_translation_key = "other_uses_today"
    _attr_icon = "mdi:counter"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, fp) -> None:
        super().__init__(fp, "uses_today")

    @property
    def last_reset(self):
        return dt_util.start_of_local_day()

    @property
    def native_value(self) -> int:
        return len(self._uses(self.fp.today_start()))


class OtherWaterToday(_Other, SensorEntity):
    _attr_translation_key = "other_water_today"
    _attr_device_class = SensorDeviceClass.WATER
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_suggested_display_precision = 1

    _unrecorded_attributes = frozenset({"unit", "fixture_id", "kind", "room", "week", "usual", "recent", "uses_today"})

    def __init__(self, fp) -> None:
        super().__init__(fp, "water_today")

    @property
    def last_reset(self):
        return dt_util.start_of_local_day()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return report.fixture(self.fp, None)

    @property
    def native_value(self) -> float:
        return round(sum(r.volume for r in self._uses(self.fp.today_start())), 2)


class OtherLastUsed(_Other, SensorEntity):
    _attr_translation_key = "other_last_used"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, fp) -> None:
        super().__init__(fp, "last_used")

    @property
    def native_value(self):
        rs = self._uses()
        return dt_util.utc_from_timestamp(max(r.start for r in rs)) if rs else None

