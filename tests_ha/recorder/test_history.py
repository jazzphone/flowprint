"""Flowprint learns from the recorder's history when it's set up, so fixtures show up on day one."""

from __future__ import annotations

import datetime as dt

from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.flowprint.const import DOMAIN

from ..test_integration import ENTRY_ID, FLOW, flush, set_flow


async def test_it_learns_from_the_recorders_history(hass: HomeAssistant, hass_storage, freezer) -> None:
    from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

    hass.config.units = US_CUSTOMARY_SYSTEM
    set_flow(hass, 0.0)
    freezer.tick(dt.timedelta(minutes=5))
    for _ in range(3):  # three flushes an hour apart, before Flowprint was set up
        await flush(hass, freezer)
        freezer.tick(dt.timedelta(hours=1))
    await async_wait_recording_done(hass)
    entry = MockConfigEntry(domain=DOMAIN, entry_id=ENTRY_ID, title="Flowprint", data={"flow_sensor": FLOW},
                            options={"rooms": [], "appliances": [], "history_days": 1})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    fp = entry.runtime_data
    assert fp.history_status == "done" and len(fp.book.records) == 3
    assert hass.states.get("sensor.flowprint_fixtures_to_review").attributes["history"] == "done"


async def test_new_hint_sensors_are_read_again_for_the_uses_kept(hass: HomeAssistant, hass_storage, freezer) -> None:
    from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

    hass.config.units = US_CUSTOMARY_SYSTEM
    set_flow(hass, 0.0)
    hass.states.async_set("sensor.tank_lower", "120", {"unit_of_measurement": "°F", "device_class": "temperature"})
    freezer.tick(dt.timedelta(minutes=5))
    for temp in ("119.9", "119.8"):  # two cold flushes: the tank barely moves
        await flush(hass, freezer)
        hass.states.async_set("sensor.tank_lower", temp, {"unit_of_measurement": "°F", "device_class": "temperature"})
        freezer.tick(dt.timedelta(hours=1))
    await async_wait_recording_done(hass)
    entry = MockConfigEntry(domain=DOMAIN, entry_id=ENTRY_ID, title="Flowprint", data={"flow_sensor": FLOW},
                            options={"rooms": [], "appliances": [], "history_days": 1})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert all("hot" not in r.context for r in entry.runtime_data.book.records)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "water_heater": "sensor.tank_lower"})
    await hass.async_block_till_done(wait_background_tasks=True)
    records = entry.runtime_data.book.records
    assert len(records) == 2 and all(r.context.get("hot") == "cold" for r in records)
