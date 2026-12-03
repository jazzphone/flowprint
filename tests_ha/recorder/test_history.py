"""Flowprint learns from the recorder's history when it's set up, so fixtures show up on day one."""

from __future__ import annotations

import datetime as dt

from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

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


async def test_a_shower_running_through_a_restart_is_one_use(hass: HomeAssistant, hass_storage, freezer) -> None:
    """(0.2.34) The house, 2026-12-02: Home Assistant restarted 22 minutes into a shower, which was cut there and its end
    never kept. The meter is read back from the recorder at the start: the shower is one use, start to end."""
    import random

    from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

    hass.config.units = US_CUSTOMARY_SYSTEM
    set_flow(hass, 0.0)
    freezer.tick(dt.timedelta(minutes=5))
    await flush(hass, freezer)  # (a run taken before: where the read back starts)
    freezer.tick(dt.timedelta(minutes=30))
    await async_wait_recording_done(hass)
    entry = MockConfigEntry(domain=DOMAIN, entry_id=ENTRY_ID, title="Flowprint", data={"flow_sensor": FLOW},
                            options={"rooms": [], "appliances": [], "history_days": 1})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await flush(hass, freezer)
    freezer.tick(dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    rng = random.Random(3)

    async def shower(minutes: float) -> None:
        for _ in range(int(minutes * 15)):
            set_flow(hass, round(1.4 * rng.uniform(0.98, 1.02), 3))
            freezer.tick(dt.timedelta(seconds=4))
            await hass.async_block_till_done()

    await shower(6)
    n = len(entry.runtime_data.book.records)
    assert await hass.config_entries.async_unload(entry.entry_id)  # (Home Assistant stopping, the shower running)
    await hass.async_block_till_done()
    freezer.tick(dt.timedelta(seconds=30))  # (Home Assistant down: nothing recorded)
    set_flow(hass, 0.0)  # (the meter's zero as Home Assistant starts, before its first reading)
    freezer.tick(dt.timedelta(seconds=3))
    await async_wait_recording_done(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await shower(6)
    set_flow(hass, 0.0)
    freezer.tick(dt.timedelta(seconds=40))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    records = entry.runtime_data.book.records
    assert len(records) == n + 1, [(round(r.duration), round(r.volume, 1)) for r in records]
    assert 12 * 60 <= records[-1].duration <= 13 * 60 and abs(records[-1].volume / 3.785 - 1.4 * 12.55) < 1.0
