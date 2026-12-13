"""Flowprint in a running Home Assistant: setup, uses, kept fixtures, services, the review and a leak."""

from __future__ import annotations

import asyncio
import datetime as dt
import random

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_fire_time_changed

from custom_components.flowprint.const import DOMAIN, EVENT_USE
from custom_components.flowprint.engine import GPM, Book, Use
from custom_components.flowprint.entity import find_device

FLOW = "sensor.water_flow"
ENTRY_ID = "fp_test_entry"
FLOW_ATTRS = {"unit_of_measurement": "gal/min", "device_class": "volume_flow_rate"}


def set_flow(hass: HomeAssistant, gpm: float) -> None:
    hass.states.async_set(FLOW, str(gpm), FLOW_ATTRS)


def book_with(kept: bool, n: int = 30, rooms: tuple[str, ...] = ()) -> dict:
    """A stored book with n flushes from the last days: one fixture, named Hall Toilet if kept; from these rooms in
    turn, if any."""
    book = Book()
    now = dt_util.utcnow().timestamp()
    rng = random.Random(1)
    for i in range(n):
        flow = 3.0 * GPM * rng.uniform(0.96, 1.04)
        start = now - 86400 * 4 + i * 3600 * 2  # (all before today, whatever the time: the last ~26 h ago)
        dur = 32 * rng.uniform(0.92, 1.08)
        ctx = {"room": rooms[i % len(rooms)], "rooms": rooms[i % len(rooms)], "hot": "cold",
               "hot_rate": "0.0100"} if rooms else {}
        book.add(Use(start=start, end=start + dur, flow=flow, peak=flow, volume=flow * dur / 60), ctx)
    book.regroup()
    (fx,) = book.fixtures.values()
    if kept:
        book.rename(fx.id, "Hall Toilet")
    return {"version": 1, "minor_version": 1, "key": f"{DOMAIN}.{ENTRY_ID}",
            "data": {"book": book.to_dict(), "history_done": True}}


async def setup(hass: HomeAssistant, hass_storage=None, stored=None, options=None) -> MockConfigEntry:
    hass.config.units = US_CUSTOMARY_SYSTEM  # the house's units: gallons
    set_flow(hass, 0.0)
    if stored is not None:
        hass_storage[f"{DOMAIN}.{ENTRY_ID}"] = stored
    entry = MockConfigEntry(domain=DOMAIN, entry_id=ENTRY_ID, title="Flowprint", data={"flow_sensor": FLOW},
                            options=options or {"rooms": [], "appliances": [], "history_days": 0})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def flush(hass: HomeAssistant, freezer, gpm: float = 3.0, secs: int = 32) -> None:
    """A flush as a Droplet draws it: up, a plateau, a fast drop, the meter's ramp, zero."""
    rng = random.Random(secs)
    for value in [1.4, gpm * 0.9] + [gpm * rng.uniform(0.97, 1.03) for _ in range(secs // 4)]:
        set_flow(hass, round(value, 3))
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    for value in (0.6, 0.45, 0.32, 0.2, 0.1, 0.04):
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=8))
        await hass.async_block_till_done()
    set_flow(hass, 0.0)
    await hass.async_block_till_done()


# --- setup -----------------------------------------------------------------------------------------------------------


async def test_setup_takes_a_flow_sensor_and_the_defaults(hass: HomeAssistant) -> None:
    set_flow(hass, 0.0)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"flow_sensor": FLOW})
    assert result["step_id"] == "rooms"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "appliances"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "leaks"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"quiet_from": 0, "quiet_to": 5, "continuous_minutes": 60, "history_days": 0},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"flow_sensor": FLOW}
    assert result["options"]["continuous_minutes"] == 60 and result["options"]["rooms"] == []
    await hass.async_block_till_done()
    assert hass.states.get("sensor.flowprint_last_use") is not None


async def test_setup_refuses_a_sensor_that_isnt_a_flow(hass: HomeAssistant) -> None:
    hass.states.async_set("sensor.power", "12", {"unit_of_measurement": "W"})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"flow_sensor": "sensor.power"})
    assert result["errors"] == {"flow_sensor": "not_flow"}


async def test_a_power_appliance_asks_for_its_threshold(hass: HomeAssistant) -> None:
    set_flow(hass, 0.0)
    hass.states.async_set("sensor.washer_power", "3.2", {"unit_of_measurement": "W", "device_class": "power",
                                                         "friendly_name": "Washer power"})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"flow_sensor": FLOW})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"appliances": ["sensor.washer_power"]})
    assert result["step_id"] == "appliance" and result["description_placeholders"]["now"] == "3.2 W"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Washer", "on_above": 40})
    assert result["step_id"] == "leaks"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"quiet_from": 0, "quiet_to": 5, "continuous_minutes": 60, "history_days": 0},
    )
    (washer,) = result["options"]["appliances"]
    assert washer == {"entity_id": "sensor.washer_power", "name": "Washer", "on_above": 40.0, "within_s": 600.0}


# --- running ---------------------------------------------------------------------------------------------------------


async def test_a_flush_becomes_a_use(hass: HomeAssistant, freezer) -> None:
    events = async_capture_events(hass, EVENT_USE)
    await setup(hass)
    await flush(hass, freezer)
    assert len(events) == 1
    assert 25 <= events[0].data["duration_s"] <= 40
    assert hass.states.get("sensor.flowprint_last_use").state == "Unsorted"
    water = float(hass.states.get("sensor.flowprint_water_today").state)
    assert 1.2 < water < 2.6  # gallons: Home Assistant shows the US unit system's


async def test_a_kept_fixture_is_a_device_whose_uses_count(hass: HomeAssistant, hass_storage, freezer) -> None:
    await setup(hass, hass_storage, book_with(kept=True))
    uses = hass.states.get("sensor.hall_toilet_uses_today")
    assert uses is not None
    before = int(uses.state)
    await flush(hass, freezer)
    assert int(hass.states.get("sensor.hall_toilet_uses_today").state) == before + 1
    assert hass.states.get("sensor.flowprint_last_use").state == "Hall Toilet"
    device = find_device(dr.async_get(hass), (DOMAIN, f"{ENTRY_ID}_f1"), ENTRY_ID)
    assert device is not None and device.name == "Hall Toilet" and device.model == "Toilet"


async def test_get_fixtures_and_rename(hass: HomeAssistant, hass_storage) -> None:
    await setup(hass, hass_storage, book_with(kept=False))
    report = await hass.services.async_call(DOMAIN, "get_fixtures", {}, blocking=True, return_response=True)
    (fx,) = report["fixtures"]
    assert fx["kind"] == "toilet" and not fx["kept"] and fx["uses"] == 30
    assert hass.states.get("sensor.flowprint_fixtures_to_review").state == "1"
    await hass.services.async_call(DOMAIN, "rename_fixture", {"fixture_id": fx["id"], "name": "Hall Toilet"},
                                   blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hall_toilet_uses_today") is not None
    assert hass.states.get("sensor.flowprint_fixtures_to_review").state == "0"


async def test_a_bad_correction_says_why(hass: HomeAssistant, hass_storage) -> None:
    from homeassistant.exceptions import ServiceValidationError

    await setup(hass, hass_storage, book_with(kept=False))
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "split_by_room", {"fixture_id": "f1"}, blocking=True)


async def test_the_review_names_a_candidate(hass: HomeAssistant, hass_storage) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=False))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "review"})
    assert result["step_id"] == "review_one"  # nothing sure (no room sensors), so straight to one by one
    placeholders = result["description_placeholders"]
    assert placeholders["position"] == "1 of 1" and "gal/min" in placeholders["flow"]
    assert placeholders["recommendation"] == "Keep it as Toilet" and placeholders["confidence"] == "low"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"choice": "keep_as", "name": "Kids' Toilet", "kind": "toilet"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kids_toilet_uses_today") is not None


async def test_the_review_says_when_theres_nothing_yet(hass: HomeAssistant) -> None:
    entry = await setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "review"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "nothing_to_review"


async def test_water_that_never_stops_turns_on_continuous_flow(hass: HomeAssistant, freezer) -> None:
    await setup(hass, options={"rooms": [], "appliances": [], "history_days": 0, "continuous_minutes": 30})
    sensor = "binary_sensor.flowprint_continuous_flow"
    for i in range(70):  # 35 minutes at about 2 gal/min, a reading every 30 s
        set_flow(hass, round(2.0 + 0.01 * (i % 5), 3))
        freezer.tick(dt.timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    state = hass.states.get(sensor)
    assert state.state == "on" and "without stopping" in state.attributes["details"]
    set_flow(hass, 0.0)
    freezer.tick(dt.timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(sensor).state == "off"


async def test_it_unloads_and_keeps_its_book(hass: HomeAssistant, hass_storage, freezer) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=True))
    await flush(hass, freezer)
    assert await hass.config_entries.async_unload(entry.entry_id)
    stored = hass_storage[f"{DOMAIN}.{ENTRY_ID}"]["data"]["book"]
    assert len(stored["records"]) == 31



async def test_it_has_its_own_icon(hass: HomeAssistant) -> None:
    from homeassistant.loader import async_get_integration

    integration = await async_get_integration(hass, DOMAIN)
    assert integration.has_branding


async def test_setup_suggests_peoples_room_sensors_and_water_machines(hass: HomeAssistant) -> None:
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er

    from custom_components.flowprint.config_flow import suggest_appliances, suggest_rooms

    areas, ents = ar.async_get(hass), er.async_get(hass)
    where = {name: areas.async_create(name).id for name in ("Hall Bathroom", "Laundry Room", "Garage", "Office")}

    def add(entity_id: str, area: str, device_class: str | None = None) -> None:
        domain, object_id = entity_id.split(".")
        ents.async_get_or_create(domain, "test", object_id, suggested_object_id=object_id,
                                 original_device_class=device_class)
        ents.async_update_entity(entity_id, area_id=where[area])
        hass.states.async_set(entity_id, "off", {"device_class": device_class} if device_class else {})

    add("binary_sensor.hall_bathroom_motion", "Hall Bathroom", "motion")
    add("light.hall_bathroom_vanity", "Hall Bathroom")
    add("binary_sensor.hall_bathroom_camera_motion", "Hall Bathroom", "motion")
    add("binary_sensor.hall_bathroom_radar_target", "Hall Bathroom", "occupancy")
    add("binary_sensor.hall_bathroom_door", "Hall Bathroom", "door")
    add("binary_sensor.laundry_room_occupancy", "Laundry Room", "occupancy")
    add("light.laundry_room_light", "Laundry Room")
    add("light.washer_drum_light", "Laundry Room")
    add("binary_sensor.washer_finish", "Laundry Room", "motion")
    add("binary_sensor.garage_motion", "Garage", "motion")
    add("binary_sensor.car_user_present", "Garage", "presence")
    add("binary_sensor.office_motion", "Office", "motion")
    assert suggest_rooms(hass) == [
        "binary_sensor.hall_bathroom_motion", "binary_sensor.laundry_room_occupancy", "light.hall_bathroom_vanity",
        "light.laundry_room_light",
    ]

    power = {"unit_of_measurement": "W", "device_class": "power"}
    hass.states.async_set("binary_sensor.washer_running", "off", {"device_class": "running"})
    hass.states.async_set("sensor.refrigerator_power", "80", power)
    hass.states.async_set("sensor.office_power", "40", power)  # "office" has "ice" in it, but isn't one
    hass.states.async_set("sensor.crawl_space_dehumidifier_power", "300", power)
    assert suggest_appliances(hass) == ["binary_sensor.washer_running", "sensor.refrigerator_power"]


async def test_the_review_accepts_the_sure_ones_at_once(hass: HomeAssistant, hass_storage) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=False, n=60, rooms=("Hall Bath", "Hall Bath", "Primary Bath")))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "review"})
    assert result["step_id"] == "review" and result["description_placeholders"]["count"] == "1"
    assert "Split it into Hall Bath Toilet and Primary Bath Toilet" in result["description_placeholders"]["sure"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"choice": "accept_all"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hall_bath_toilet_uses_today") is not None
    assert hass.states.get("sensor.primary_bath_toilet_uses_today") is not None


async def test_get_fixtures_says_each_candidates_recommendation(hass: HomeAssistant, hass_storage) -> None:
    await setup(hass, hass_storage, book_with(kept=False, n=60, rooms=("Hall Bath", "Primary Bath")))
    report = await hass.services.async_call(DOMAIN, "get_fixtures", {}, blocking=True, return_response=True)
    (fx,) = report["fixtures"]
    rec = fx["recommendation"]
    assert rec["action"] == "split_by_room" and rec["confidence"] == "high"
    await hass.services.async_call(DOMAIN, "accept_recommendation", {"fixture_id": fx["id"]}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hall_bath_toilet_uses_today") is not None


async def test_hot_water_is_added_to_a_use_ten_minutes_after(hass: HomeAssistant, freezer) -> None:
    hass.states.async_set("sensor.tank_lower", "120", {"unit_of_measurement": "°F", "device_class": "temperature"})
    entry = await setup(hass, options={"rooms": [], "appliances": [], "history_days": 0,
                                       "water_heater": "sensor.tank_lower"})
    await flush(hass, freezer, gpm=2.2, secs=120)  # a hot draw: the tank drops while it runs and after
    for temp in ("118", "112", "108"):
        hass.states.async_set("sensor.tank_lower", temp, {"unit_of_measurement": "°F", "device_class": "temperature"})
        freezer.tick(dt.timedelta(minutes=2))
        await hass.async_block_till_done()
    rec = entry.runtime_data.last_use
    assert "hot" not in rec.context
    freezer.tick(dt.timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert rec.context["hot"] == "hot"


async def test_configure_scans_the_power_sensors(hass: HomeAssistant, hass_storage, monkeypatch) -> None:
    from custom_components.flowprint import config_flow

    stored = book_with(kept=True, n=120)
    entry = await setup(hass, hass_storage, stored)
    fp = entry.runtime_data
    rng = random.Random(2)
    for i in range(60):  # faucet uses between the flushes, while the washer is off
        flow = 0.6 * GPM * rng.uniform(0.96, 1.04)
        start = min(r.start for r in fp.book.records) + 3600 + i * 3600 * 4
        fp.book.add(Use(start=start, end=start + 30, flow=flow, peak=flow, volume=flow / 2))
    fp.book.regroup()
    starts = sorted(r.start for r in fp.book.records if r.flow < 2 * GPM)  # the washer runs with the faucet-like fills
    first = min(r.start for r in fp.book.records)
    span = max(r.end for r in fp.book.records) - first
    peaks = [(t, 400.0 if any(s - 600 <= t <= s + 300 for s in starts) else 3.0)
             for t in [first - 3600 + 300 * i for i in range(int(span / 300) + 30)]]
    hass.states.async_set("sensor.washer_power", "3", {"unit_of_measurement": "W", "device_class": "power"})

    async def fake_peaks(hass_, days):
        return {"sensor.washer_power": peaks}

    monkeypatch.setattr(config_flow, "power_peaks", fake_peaks)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "rooms"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"rooms": []})
    assert result["step_id"] == "appliances"
    assert "sensor.washer_power" in result["description_placeholders"]["found"]
    assert "Faucet" in result["description_placeholders"]["found"]


async def test_removing_flowprint_deletes_its_uses_and_fixtures(hass: HomeAssistant, hass_storage) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=True))
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{ENTRY_ID}" not in hass_storage


async def test_other_holds_everything_not_kept_so_the_water_adds_up(hass: HomeAssistant, hass_storage, freezer) -> None:
    await setup(hass, hass_storage, book_with(kept=True))
    await flush(hass, freezer)  # a flush: Hall Toilet's
    await flush(hass, freezer, gpm=0.4, secs=20)  # a sip at no kept fixture: Other's
    total = float(hass.states.get("sensor.flowprint_water_today").state)
    toilet = float(hass.states.get("sensor.hall_toilet_water_today").state)
    other = hass.states.get("sensor.other_water_today")
    assert other is not None and float(other.state) > 0
    assert toilet + float(other.state) == pytest.approx(total, abs=0.02)
    assert int(hass.states.get("sensor.other_uses_today").state) >= 1
    for eid in ("sensor.other_water_today", "sensor.hall_toilet_water_today", "sensor.flowprint_water_today"):
        attrs = hass.states.get(eid).attributes
        assert attrs["state_class"] == "total" and attrs["device_class"] == "water"


async def test_a_fixture_kept_by_mistake_can_be_removed(hass: HomeAssistant, hass_storage) -> None:
    await setup(hass, hass_storage, book_with(kept=True))
    assert hass.states.get("sensor.hall_toilet_uses_today") is not None
    await hass.services.async_call(DOMAIN, "remove_fixture", {"fixture_id": "f1"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hall_toilet_uses_today") is None
    device = find_device(dr.async_get(hass), (DOMAIN, f"{ENTRY_ID}_f1"), ENTRY_ID)
    assert device is None


async def test_check_kept_fixtures_renames_one_still_named_for_its_shape(hass: HomeAssistant, hass_storage) -> None:
    stored = book_with(kept=False, n=40, rooms=("Hall Bath",))
    book = Book.from_dict(stored["data"]["book"])
    (fx,) = book.fixtures.values()
    book.rename(fx.id, "Toilet 1")  # kept under its shape's name
    stored["data"]["book"] = book.to_dict()
    entry = await setup(hass, hass_storage, stored)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "check_kept"})
    assert result["step_id"] == "check_kept"
    assert result["description_placeholders"]["recommendation"] == "Rename it Hall Bath Toilet"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"choice": "accept"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.book.fixtures[fx.id].name == "Hall Bath Toilet"
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "check_kept"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "kept_all_good"


async def test_the_water_sensors_carry_what_a_dashboard_draws(hass: HomeAssistant, hass_storage, freezer) -> None:
    await setup(hass, hass_storage, book_with(kept=True))
    await flush(hass, freezer)
    house = hass.states.get("sensor.flowprint_water_today").attributes
    assert house["unit"]["volume"] == "L" and len(house["hours"]) == 24
    assert sum(sum(h.values()) for h in house["hours"]) > 0
    (row,) = [f for f in house["fixtures"] if f["name"] == "Hall Toilet"]
    assert row["kind"] == "toilet" and row["uses"] == 1
    assert house["usual_day_liters"] is not None
    toilet = hass.states.get("sensor.hall_toilet_water_today").attributes
    assert toilet["kind"] == "toilet" and toilet["fixture_id"] == "f1" and len(toilet["week"]) == 7
    assert toilet["uses_today"] == 1
    assert toilet["usual"]["duration_s"] > 20 and len(toilet["recent"]) == 5
    other = hass.states.get("sensor.other_water_today").attributes
    assert other["kind"] == "other" and other["fixture_id"] is None


# --- 0.2.7 -----------------------------------------------------------------------------------------------------------


async def test_a_bathrooms_humidity_is_suggested_and_says_where_a_shower_was(hass: HomeAssistant, freezer) -> None:
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er

    from custom_components.flowprint.config_flow import suggest_rooms

    areas, ents = ar.async_get(hass), er.async_get(hass)
    where = {name: areas.async_create(name).id for name in ("Hall Bathroom", "Kitchen")}
    hum = {"unit_of_measurement": "%", "device_class": "humidity"}
    for eid, area in (("sensor.hall_bathroom_humidity", "Hall Bathroom"), ("sensor.kitchen_humidity", "Kitchen")):
        ents.async_get_or_create("sensor", "test", eid.split(".")[1], suggested_object_id=eid.split(".")[1],
                                 original_device_class="humidity")
        ents.async_update_entity(eid, area_id=where[area])
        hass.states.async_set(eid, "48", hum)
    assert suggest_rooms(hass) == ["sensor.hall_bathroom_humidity"]  # a kitchen's air says nothing of a shower

    entry = await setup(hass, options={"rooms": ["sensor.hall_bathroom_humidity"], "appliances": [], "history_days": 0})
    assert [h.room for h in entry.runtime_data.hints.humidity] == ["Hall Bathroom"]
    await flush(hass, freezer, gpm=2.2, secs=300)
    rec = entry.runtime_data.last_use
    for value in ("55", "66", "72"):
        hass.states.async_set("sensor.hall_bathroom_humidity", value, hum)
        freezer.tick(dt.timedelta(minutes=3))
        await hass.async_block_till_done()
    assert "humid" not in rec.context
    freezer.tick(dt.timedelta(minutes=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert rec.context["humid"] == "Hall Bathroom"


async def test_a_use_says_what_else_it_could_have_been_and_can_be_moved(hass: HomeAssistant, hass_storage, freezer) -> None:
    await setup(hass, hass_storage, book_with(kept=True))
    events = async_capture_events(hass, EVENT_USE)
    await flush(hass, freezer)
    (ev,) = events
    assert ev.data["kind"] == "toilet" and ev.data["alternatives"] == []  # one kept fixture: nothing else it could be
    recent = hass.states.get("sensor.hall_toilet_water_today").attributes["recent"]
    assert recent[0]["id"] == ev.data["use_id"]
    await hass.services.async_call(DOMAIN, "relabel_use", {"use_id": recent[0]["id"], "fixture_id": None}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hall_toilet_water_today").attributes["recent"][0]["id"] != ev.data["use_id"]
    # 0.2.39: with a name, the use is a new kept fixture of its own (a tub filled once, no lesson caught it)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.services.async_call(DOMAIN, "relabel_use", {"use_id": ev.data["use_id"], "name": "Hall  Bath",
                                                           "kind": "bath"}, blocking=True)
    fp = entry.runtime_data
    rec = next(r for r in fp.book.records if r.id == ev.data["use_id"])
    fx = fp.book.fixtures[rec.fixture]
    assert (fx.name, fx.kind, fx.confirmed, rec.pinned) == ("Hall Bath", "bath", True, True)
    fp.book.regroup()
    assert rec.fixture == fx.id


async def test_the_ask_which_fixture_blueprint_is_valid(hass: HomeAssistant) -> None:
    from pathlib import Path

    from homeassistant.components.blueprint.models import Blueprint
    from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
    from homeassistant.util.yaml import load_yaml

    path = Path(__file__).parents[1] / "blueprints/automation/flowprint/ask_which_fixture.yaml"
    bp = Blueprint(load_yaml(path), expected_domain="automation", schema=BLUEPRINT_SCHEMA)
    assert set(bp.inputs) == {"phone", "kinds", "only_unsure", "gap", "from_time", "to_time"}


async def test_running_now_guesses_and_a_pick_labels_the_use(hass: HomeAssistant, hass_storage, freezer) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=True))
    sel = "select.flowprint_running_now"
    assert hass.states.get(sel).state == "Nothing running"
    assert hass.states.get(sel).attributes["options"] == ["Nothing running", "Not sure", "Hall Toilet", "Not a fixture"]
    # the water starts like a flush: the guess is the toilet
    for value in (1.4, 2.7, 3.0, 3.05, 2.98):
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    st = hass.states.get(sel)
    assert st.state == "Hall Toilet" and st.attributes["running"] is True
    # someone says it's no fixture's while it runs: the use goes to Other when it ends
    await hass.services.async_call("select", "select_option", {"entity_id": sel, "option": "Not a fixture"}, blocking=True)
    assert hass.states.get(sel).state == "Not a fixture"
    for value in (3.0, 3.02, 2.97, 3.01, 0.6, 0.45, 0.32, 0.2, 0.1, 0.04, 0.0):  # it runs on, then stops
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    rec = entry.runtime_data.last_use
    assert rec.fixture is None and rec.pinned
    # right after, the use that ended can still be put right
    await hass.services.async_call("select", "select_option", {"entity_id": sel, "option": "Hall Toilet"}, blocking=True)
    assert rec.fixture == "f1" and hass.states.get(sel).state == "Hall Toilet"
    freezer.tick(dt.timedelta(minutes=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(sel).state == "Nothing running"
    with pytest.raises(Exception, match="No water is running"):
        await hass.services.async_call("select", "select_option", {"entity_id": sel, "option": "Hall Toilet"}, blocking=True)


async def test_teaching_a_new_fixture_learns_the_next_use(hass: HomeAssistant, hass_storage, freezer) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=True))
    taught = async_capture_events(hass, "flowprint_taught")
    await hass.services.async_call(DOMAIN, "teach", {"name": "Hall Sink", "kind": "faucet"}, blocking=True)
    assert hass.states.get("select.flowprint_running_now").attributes["teaching"]["fixture"] == "Hall Sink"
    await flush(hass, freezer, gpm=1.1, secs=24)
    (ev,) = taught
    assert ev.data["fixture"] == "Hall Sink" and ev.data["uses"] == 1 and ev.data["clean"] is True
    fx = entry.runtime_data.book.fixtures[ev.data["fixture_id"]]
    assert fx.confirmed and fx.kind == "faucet" and entry.runtime_data.teaching is None
    await hass.async_block_till_done()
    assert hass.states.get("sensor.hall_sink_uses_today").state == "1"


async def test_teaching_an_appliance_counts_every_fill_until_its_time_is_up(hass: HomeAssistant, hass_storage, freezer) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=True))
    taught = async_capture_events(hass, "flowprint_taught")
    await hass.services.async_call(DOMAIN, "teach", {"name": "Washer", "appliance": True, "minutes": 20}, blocking=True)
    for _ in range(3):
        await flush(hass, freezer, gpm=2.0, secs=40)
        freezer.tick(dt.timedelta(minutes=2))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert not taught and entry.runtime_data.teaching["uses"] == 3
    freezer.tick(dt.timedelta(minutes=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    (ev,) = taught
    assert ev.data["uses"] == 3 and entry.runtime_data.book.fixtures[ev.data["fixture_id"]].kind == "appliance"


async def test_each_kept_fixture_has_a_teach_button(hass: HomeAssistant, hass_storage, freezer, monkeypatch) -> None:
    from homeassistant.components import persistent_notification

    said = []
    monkeypatch.setattr(persistent_notification, "async_create",
                        lambda hass_, message, title=None, notification_id=None: said.append((title, message)))
    entry = await setup(hass, hass_storage, book_with(kept=True))
    assert hass.states.get("button.hall_toilet_teach") is not None
    taught = async_capture_events(hass, "flowprint_taught")
    await hass.services.async_call("button", "press", {"entity_id": "button.hall_toilet_teach"}, blocking=True)
    assert entry.runtime_data.teaching["fixture_id"] == "f1"
    assert said[-1][0] == "Flowprint is learning Hall Toilet" and "Run **Hall Toilet** now" in said[-1][1]  # a button can't show a window
    await flush(hass, freezer)
    (ev,) = taught
    assert ev.data["fixture_id"] == "f1" and ev.data["uses"] == 1 and entry.runtime_data.last_use.pinned
    assert said[-1][0] == "Flowprint learned Hall Toilet" and "gal/min for" in said[-1][1]
    # not their water: Forget last lesson puts the use back where Flowprint had it
    rec = entry.runtime_data.last_use
    await hass.services.async_call("button", "press", {"entity_id": "button.flowprint_forget_last_lesson"}, blocking=True)
    assert not rec.pinned


# --- 0.2.8: what's in each room ---------------------------------------------------------------------------------------


async def test_setup_asks_whats_in_each_room_and_flowprint_keeps_to_it(hass: HomeAssistant, hass_storage) -> None:
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er

    areas, ents = ar.async_get(hass), er.async_get(hass)
    where = {name: areas.async_create(name).id for name in ("Hall Bathroom", "Kid's Bathroom")}
    for eid, area in (("binary_sensor.hall_bathroom_motion", "Hall Bathroom"), ("binary_sensor.kids_bathroom_motion", "Kid's Bathroom")):
        ents.async_get_or_create("binary_sensor", "test", eid.split(".")[1], suggested_object_id=eid.split(".")[1],
                                 original_device_class="motion")
        ents.async_update_entity(eid, area_id=where[area])
        hass.states.async_set(eid, "off", {"device_class": "motion"})
    set_flow(hass, 0.0)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"flow_sensor": FLOW})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"rooms": ["binary_sensor.hall_bathroom_motion", "binary_sensor.kids_bathroom_motion"]})
    assert result["step_id"] == "room" and result["description_placeholders"]["room"] == "Hall Bathroom"
    defaults = {k.schema: k.default() for k in result["data_schema"].schema if k.schema != "others"}
    assert defaults == {"toilets": 1, "showers": 1, "baths": 0, "sinks": 1, "appliances": 0}  # a bathroom, by its name
    result = await hass.config_entries.flow.async_configure(result["flow_id"], defaults)
    assert result["description_placeholders"]["room"] == "Kid's Bathroom"
    result = await hass.config_entries.flow.async_configure(  # a sink and nothing else
        result["flow_id"], {"toilets": 0, "showers": 0, "baths": 0, "sinks": 1, "appliances": 0})
    assert result["step_id"] == "appliances"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"quiet_from": 0, "quiet_to": 5, "continuous_minutes": 60, "history_days": 0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    inv = result["options"]["inventory"]
    assert inv["Kid's Bathroom"] == {"toilet": 0, "shower": 0, "bath": 0, "faucet": 1, "appliance": 0}
    await hass.async_block_till_done()
    fp = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    assert not fp.book.may_have("Kid's Bathroom", "toilet") and fp.book.may_have("Hall Bathroom", "shower")
    # nothing kept yet: every fixture said is not found yet, on the review sensor
    nf = hass.states.get("sensor.flowprint_fixtures_to_review").attributes["not_found"]
    assert {"room": "Kid's Bathroom", "kind": "faucet", "count": 1} in nf and len(nf) == 4


async def test_configure_says_whats_not_found_and_teaches_it(hass: HomeAssistant, hass_storage) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=True), options={
        "rooms": [], "appliances": [], "history_days": 0,
        "inventory": {"Hall": {"toilet": 1, "faucet": 1}}})  # the kept fixture is "Hall Toilet": the sink isn't found
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "teach" in result["menu_options"]
    review = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "review"})
    assert review["type"] is FlowResultType.ABORT and "Hall: sink" in review["description_placeholders"]["not_found"]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "teach"})
    options = [o["value"] for o in result["data_schema"].schema["fixture"].config["options"]]
    assert options == ["new|Hall|faucet", "f1", "other|"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"fixture": "new|Hall|faucet"})
    assert result["type"] is FlowResultType.SHOW_PROGRESS and result["step_id"] == "teach_on"  # the walk-through begins
    assert result["description_placeholders"]["what"] == "Hall Faucet"
    hass.config_entries.options.async_abort(result["flow_id"])
    tc = entry.runtime_data.teaching
    assert tc["name"] == "Hall Faucet" and tc["kind"] == "faucet" and tc["once"]
    assert entry.options["inventory"] == {"Hall": {"toilet": 1, "faucet": 1}}  # teaching changed nothing in the settings


async def test_teach_walks_through_on_countdown_off_and_can_forget(hass: HomeAssistant, hass_storage, freezer) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=True), options={
        "rooms": [], "appliances": [], "history_days": 0, "inventory": {"Hall": {"toilet": 1, "faucet": 1}}})
    fp = entry.runtime_data
    flows = hass.config_entries.options
    r = await flows.async_init(entry.entry_id)
    flow = r["flow_id"]
    r = await flows.async_configure(flow, {"next_step_id": "teach"})
    r = await flows.async_configure(flow, {"fixture": "new|Hall|faucet"})
    assert r["type"] is FlowResultType.SHOW_PROGRESS and r["step_id"] == "teach_on"
    assert r["description_placeholders"]["what"] == "Hall Faucet" and "not full open" in r["description_placeholders"]["how"]
    assert r["description_placeholders"]["reading"] == "0.0 gal/min"  # the meter's reading, so you see it's watching
    seen, readings = [], []
    for step in range(40):  # the water as a sink runs it: on, steady, then off once asked
        cur = flows.async_get(flow)
        seen.append(cur["step_id"])
        if cur["step_id"] == "teach_done":
            break
        if cur["step_id"] in ("teach_on", "teach_hold"):
            set_flow(hass, 0.6 if step else 1.4)
        elif cur["step_id"] == "teach_off":
            for value in (0.4, 0.2, 0.05, 0.0):
                set_flow(hass, value)
                freezer.tick(dt.timedelta(seconds=4))
                await hass.async_block_till_done()
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
        r = await flows.async_configure(flow)
        if r.get("step_id") == "teach_hold":
            readings.append(r["description_placeholders"]["reading"])
    assert readings and readings[-1] == "0.6 gal/min", readings
    assert "teach_hold" in seen and "teach_off" in seen and r["step_id"] == "teach_done", seen
    assert r["description_placeholders"]["what"] == "Hall Faucet" and "gal/min" in r["description_placeholders"]["flow"]
    fid = fp.last_taught["fixture_id"]
    assert fp.book.fixtures[fid].confirmed
    # it was someone else's water: forget it, and the fixture goes
    r = await flows.async_configure(flow, {"choice": "forget"})
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "teach_forgotten"
    assert fid not in fp.book.fixtures and fp.book.not_found() == [{"room": "Hall", "kind": "faucet", "count": 1}]


async def test_teach_something_else_by_name_and_make_it_one_with_its_lookalike(hass: HomeAssistant, hass_storage,
                                                                              freezer) -> None:
    """0.2.16: something Flowprint has no name for, taught from Configure; it runs like the room's kept toilet, and
    the person says they're one."""
    entry = await setup(hass, hass_storage, book_with(kept=True, rooms=("Hall",)), options={
        "rooms": [], "appliances": [], "history_days": 0,
        "inventory": {"Hall": {"toilet": 1, "faucet": 1, "others": ["Fridge Dispenser"]}}})
    fp = entry.runtime_data
    flows = hass.config_entries.options
    r = await flows.async_init(entry.entry_id)
    flow = r["flow_id"]
    r = await flows.async_configure(flow, {"next_step_id": "teach"})
    options = [o["value"] for o in r["data_schema"].schema["fixture"].config["options"]]
    assert options == ["new|Hall|faucet", "new|Hall|small|Hall Fridge Dispenser", "f1", "other|"]
    r = await flows.async_configure(flow, {"fixture": "other|"})
    assert r["step_id"] == "teach_new"
    r = await flows.async_configure(flow, {"room": "Hall", "name": "  ", "kind": "toilet"})
    assert r["errors"] == {"name": "name_needed"}
    r = await flows.async_configure(flow, {"room": "Hall", "name": "Back Toilet", "kind": "toilet"})
    assert r["step_id"] == "teach_on" and r["description_placeholders"]["what"] == "Hall Back Toilet"
    await flush(hass, freezer)
    for _ in range(40):
        if flows.async_get(flow)["step_id"] == "teach_done":
            break
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
        r = await flows.async_configure(flow)
    assert r["step_id"] == "teach_done"
    assert fp.last_taught["like"]["fixture"] == "Hall Toilet"
    assert "runs like **Hall Toilet**" in r["description_placeholders"]["alone"]
    choices = [o["value"] for o in r["data_schema"].schema["choice"].config["options"]]
    assert choices == ["keep", "same", "forget"]
    new = fp.last_taught["fixture_id"]
    r = await flows.async_configure(flow, {"choice": "same"})
    assert r["reason"] == "taught_same" and r["description_placeholders"]["what"] == "Hall Toilet"
    assert new not in fp.book.fixtures and fp.last_taught["merged"]


async def test_a_lesson_names_the_unnamed_group_like_it_and_forgetting_it_unnames_it(hass: HomeAssistant, hass_storage,
                                                                                    freezer) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=False, rooms=("Hall",)), options={
        "rooms": [], "appliances": [], "history_days": 0, "inventory": {"Hall": {"toilet": 1}}})
    fp = entry.runtime_data
    (group,) = fp.book.fixtures.values()
    was, n = group.name, len(fp.book.uses_of(group.id))
    await hass.services.async_call(DOMAIN, "teach", {"name": "Hall Toilet", "kind": "toilet"}, blocking=True)
    await flush(hass, freezer)
    for _ in range(6):
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    assert fp.last_taught["fixture_id"] == group.id and fp.last_taught["adopted"] == n
    assert group.confirmed and group.name == "Hall Toilet" and len(fp.book.uses_of(group.id)) == n + 1
    await hass.services.async_call(DOMAIN, "forget_lesson", {}, blocking=True)
    assert not group.confirmed and group.name == was  # (the use stays where Flowprint had put it, unpinned)
    assert len(fp.book.uses_of(group.id)) == n + 1 and not fp.book.records[-1].pinned


async def test_a_lesson_learns_only_water_that_started_after_it(hass: HomeAssistant, hass_storage, freezer) -> None:
    entry = await setup(hass, hass_storage, book_with(kept=True))
    fp = entry.runtime_data
    set_flow(hass, 0.6)  # someone's water already running
    freezer.tick(dt.timedelta(seconds=4))
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "teach", {"name": "Hall Sink", "kind": "faucet"}, blocking=True)
    for value in (0.62, 0.6, 0.0):
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    assert fp.teaching is not None and fp.teaching["uses"] == 0  # still waiting for the person's own water


async def test_a_lesson_starts_when_the_flow_rises_over_the_tail_of_someone_elses(hass: HomeAssistant, hass_storage, freezer) -> None:
    """The house, 2026-11-29: someone's water eased off on the meter (it never read 0) when the shower went on."""
    entry = await setup(hass, hass_storage, book_with(kept=True))
    fp = entry.runtime_data
    taught = async_capture_events(hass, "flowprint_taught")
    for value in (0.6, 0.62, 0.6, 0.4, 0.3, 0.2):  # someone's sink, easing off
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "teach", {"name": "Hall Shower", "kind": "shower"}, blocking=True)
    for value in (0.12, 0.08, 0.06):  # still easing off: no lesson yet
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    assert fp.teaching["started_at"] is None
    for value in [0.25, 0.6, 1.2, 1.8] + [2.0] * 12:  # the shower, rising as this meter shows it
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    assert fp.teaching["started_at"] is not None
    assert hass.states.get("select.flowprint_running_now").attributes["teaching"]["started"] is True
    for value in (1.0, 0.5, 0.2, 0.05, 0.0):
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    (ev,) = taught
    assert ev.data["uses"] == 1 and ev.data["fixture"] == "Hall Shower"
    assert ev.data["flow_lpm"] > 1.5 * 3.785 * 0.9  # the shower's flow, not the sink's tail


async def test_the_walk_through_moves_on_by_itself_as_the_page_sees_it(hass: HomeAssistant, hass_storage, freezer) -> None:
    """The page refreshes only when Home Assistant says the flow changed (data_entry_flow_progressed): no manual
    configure here except in answer to that event, as the page does. 0.2.10 stayed on its first frame (the house)."""
    entry = await setup(hass, hass_storage, book_with(kept=True), options={
        "rooms": [], "appliances": [], "history_days": 0, "inventory": {"Hall": {"toilet": 1, "faucet": 1}}})
    flows = hass.config_entries.options
    told = async_capture_events(hass, "data_entry_flow_progressed")
    r = await flows.async_init(entry.entry_id)
    flow = r["flow_id"]
    await flows.async_configure(flow, {"next_step_id": "teach"})
    await flows.async_configure(flow, {"fixture": "new|Hall|faucet"})
    frames, answered = [], 0

    async def page() -> None:  # what the page does when told: fetch the flow again
        nonlocal answered
        while answered < len(told):
            answered += 1
            if flows.async_get(flow) is not None:
                await flows.async_configure(flow)
        cur = flows._progress[flow].cur_step if flow in flows._progress else None
        if cur is not None:
            frames.append((cur["step_id"], dict(cur.get("description_placeholders") or {})))

    for value in [0.0, 0.0, 0.3, 0.6] + [0.6] * 6 + [0.3, 0.05, 0.0, 0.0]:
        set_flow(hass, value)
        for _ in range(4):  # four seconds, a tick at a time: each one-second task ends, and the screen moves on
            freezer.tick(dt.timedelta(seconds=1))
            async_fire_time_changed(hass)
            await asyncio.sleep(0)
            await hass.async_block_till_done()
            await page()
        if flow not in flows._progress or flows._progress[flow].cur_step["step_id"] == "teach_done":
            break
    steps = [s for s, _ in frames]
    readings = {p.get("reading") for s, p in frames if s in ("teach_on", "teach_hold")}
    assert "teach_hold" in steps and "teach_off" in steps and steps[-1] == "teach_done", steps
    assert "0.6 gal/min" in readings and "0.0 gal/min" in readings, readings  # the reading moved on screen
    counts = [p["seconds"] for s, p in frames if s == "teach_hold"]
    assert len(set(counts)) > 1, counts  # and the countdown did


async def test_a_lesson_ends_when_its_water_falls_back_though_the_meter_never_reads_zero(hass: HomeAssistant, hass_storage, freezer) -> None:
    """The house, 2026-11-30: the water off, the meter kept reading 0.1 gal/min, and the lesson never ended."""
    entry = await setup(hass, hass_storage, book_with(kept=True))
    fp = entry.runtime_data
    taught = async_capture_events(hass, "flowprint_taught")
    await hass.services.async_call(DOMAIN, "teach", {"name": "Hall Sink", "kind": "faucet"}, blocking=True)
    for value in [0.3, 0.6] + [0.65] * 6 + [0.4, 0.2, 0.1] + [0.1] * 4:  # on, steady, off: the meter stays at 0.1
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    (ev,) = taught
    assert ev.data["fixture"] == "Hall Sink" and ev.data["uses"] == 1 and fp.teaching is None
    assert 0.5 * 3.785 < ev.data["flow_lpm"] < 0.75 * 3.785, ev.data  # the sink's flow, not the trickle's
    assert fp.splitter.running  # the trickle goes on, a run of its own


async def test_a_dehumidifier_is_never_an_appliance(hass: HomeAssistant, hass_storage) -> None:
    """It draws no water (the house, 2026-11-30: its power ran with a third of the uses by chance)."""
    from custom_components.flowprint.config_flow import suggest_appliances
    from custom_components.flowprint.core import is_dry_machine

    assert is_dry_machine("sensor.crawl_space_dehumidifier_power") and is_dry_machine("sensor.x", "Basement Dehumidifier")
    assert not is_dry_machine("sensor.dishwasher_power") and not is_dry_machine("sensor.washer_dryer_power")
    power = {"unit_of_measurement": "W", "device_class": "power"}
    hass.states.async_set("sensor.dishwasher_power", "3", power)
    hass.states.async_set("sensor.ice_dehumidifier_power", "300", power)  # "ice" would make it a machine with water
    assert suggest_appliances(hass) == ["sensor.dishwasher_power"]
    entry = await setup(hass, hass_storage, book_with(kept=True), options={
        "rooms": [], "history_days": 0, "appliances": [
            {"entity_id": "sensor.dishwasher_power", "name": "Dishwasher", "on_above": 30, "within_s": 600},
            {"entity_id": "sensor.ice_dehumidifier_power", "name": "Crawl Space Dehumidifier", "on_above": 30, "within_s": 600}]})
    assert [h.entity_id for h in entry.runtime_data.hints.appliances] == ["sensor.dishwasher_power"]  # even if picked


async def test_an_appliances_own_water_meter_is_found_and_claims_its_fills(hass: HomeAssistant, hass_storage, freezer) -> None:
    """0.2.17: a washer that counts its own water (a sensor on its device) needs no setting: Flowprint finds the meter
    beside the appliance picked, and a reading's rise claims the fill just before it."""
    from homeassistant.helpers import entity_registry as er

    other = MockConfigEntry(domain="test")
    other.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=other.entry_id, identifiers={("test", "washer")}, name="Washer")
    ents = er.async_get(hass)
    ents.async_get_or_create("binary_sensor", "test", "washer_running", suggested_object_id="washer_running", device_id=dev.id)
    ents.async_get_or_create("sensor", "test", "washer_water", suggested_object_id="washer_water_consumption", device_id=dev.id,
                             original_device_class="water", unit_of_measurement="gal",
                             capabilities={"state_class": "total_increasing"})
    hass.states.async_set("binary_sensor.washer_running", "on")
    hass.states.async_set("sensor.washer_water_consumption", "10.0", {"unit_of_measurement": "gal"})
    entry = await setup(hass, hass_storage, book_with(kept=True), options={
        "rooms": [], "appliances": [{"entity_id": "binary_sensor.washer_running", "name": "Washer"}], "history_days": 0})
    fp = entry.runtime_data
    assert [(m.entity_id, m.name, round(m.to_liters, 3)) for m in fp.hints.meters] == [
        ("sensor.washer_water_consumption", "Washer", 3.785)]
    assert fp.book.meters == {"sensor.washer_water_consumption"}
    await flush(hass, freezer, gpm=2.4, secs=60)  # a fill
    for _ in range(4):
        set_flow(hass, 0.0)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
    fill = fp.book.records[-1]
    assert fill.context.get("sensor.washer_water_consumption") is None
    freezer.tick(dt.timedelta(minutes=6))
    read = 10.0 + fill.volume / GPM
    hass.states.async_set("sensor.washer_water_consumption", f"{read:.2f}", {"unit_of_measurement": "gal"})
    await hass.async_block_till_done()
    assert fill.context.get("sensor.washer_water_consumption") == "on"
    # 0.2.37: the next fill is read while its water still runs (its use comes when the run ends), after a moment the
    # meter was unavailable: claimed when it comes, against the last reading that was a number
    freezer.tick(dt.timedelta(minutes=10))
    count = len(fp.book.records)
    for i, value in enumerate([1.4, 2.2] + [2.4] * 15 + [0.6, 0.3, 0.1] + [0.0] * 4):
        set_flow(hass, value)
        freezer.tick(dt.timedelta(seconds=4))
        await hass.async_block_till_done()
        if i == 10:  # (the water still running)
            hass.states.async_set("sensor.washer_water_consumption", "unavailable")
            await hass.async_block_till_done()
            hass.states.async_set("sensor.washer_water_consumption", f"{read + 3.2:.2f}", {"unit_of_measurement": "gal"})
            await hass.async_block_till_done()
            assert len(fp.book.records) == count  # (its use not in the book yet)
    second = max(fp.book.records[count:], key=lambda r: r.volume)
    assert second.context.get("sensor.washer_water_consumption") == "on"
    day = dt_util.as_local(dt_util.utcnow()).date().isoformat()
    assert round(fp.meter_days["sensor.washer_water_consumption"][day] / GPM, 1) == round(fill.volume / GPM + 3.2, 1)


async def test_a_newer_way_to_claim_claims_the_last_week_again_once(hass: HomeAssistant, hass_storage) -> None:
    """0.2.38: after 0.2.37 changed what a meter may claim, the last week's uses are claimed again from the recorder's
    readings of the washer's own meter -- its claims only, the uses' rooms as they were -- and once."""
    from unittest.mock import patch

    from homeassistant.core import State
    from homeassistant.helpers import entity_registry as er

    other = MockConfigEntry(domain="test")
    other.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=other.entry_id, identifiers={("test", "washer")}, name="Washer")
    ents = er.async_get(hass)
    ents.async_get_or_create("binary_sensor", "test", "washer_running", suggested_object_id="washer_running", device_id=dev.id)
    ents.async_get_or_create("sensor", "test", "washer_water", suggested_object_id="washer_water_consumption", device_id=dev.id,
                             original_device_class="water", unit_of_measurement="gal",
                             capabilities={"state_class": "total_increasing"})
    hass.states.async_set("sensor.washer_water_consumption", "10.0", {"unit_of_measurement": "gal"})
    key = "sensor.washer_water_consumption"
    stored = book_with(kept=False, rooms=("Hall Bath",))
    recs = stored["data"]["book"]["records"]
    fill, wrong = recs[10], recs[20]
    wrong["context"][key] = "on"  # (claimed by the old rules; the meter's readings say it wasn't the washer's)
    gal = fill["volume"] / GPM
    when = lambda t: dt_util.utc_from_timestamp(t)  # noqa: E731
    readings = [State(key, "10.0", last_changed=when(fill["start"] - 600)),
                State(key, f"{10.0 + gal:.3f}", last_changed=when(fill["end"] + 300))]
    asked = []

    class Recorder:
        async def async_add_executor_job(self, fn):
            return fn()

    def significant(hass_, start, end, ids, **kw):
        asked.append(ids)
        return {key: readings}

    hass.config.components.add("recorder")
    with patch("homeassistant.components.recorder.get_instance", return_value=Recorder()), \
            patch("homeassistant.components.recorder.history.get_significant_states", significant), \
            patch("custom_components.flowprint.core.Flowprint._reread_hints"):
        entry = await setup(hass, hass_storage, stored, options={
            "rooms": [], "appliances": [{"entity_id": "binary_sensor.washer_running", "name": "Washer"}],
            "history_days": 0})
        fp = entry.runtime_data
        await hass.async_block_till_done()
        assert asked == [[key]]  # (its meter's readings only)
        by_id = {r.id: r for r in fp.book.records}
        assert by_id[fill["id"]].context.get(key) == "on" and key not in by_id[wrong["id"]].context
        assert by_id[fill["id"]].context.get("rooms") == "Hall Bath"  # (its rooms as they were)
        assert fp._data()["claims_version"] == 2
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert asked.count([key]) == 1  # (once; the restart's catch-up reads the flow back, not this)


async def test_configure_a_spot_and_its_sensors_say_who_was_at_the_sink(hass: HomeAssistant, hass_storage) -> None:
    """0.2.18: a spot (the kitchen sink), its fixture, a camera's zone and a radar's distance."""
    hass.states.async_set("binary_sensor.sink_camera", "off")
    hass.states.async_set("sensor.radar_moving_distance", "150", {"unit_of_measurement": "in", "device_class": "distance"})
    entry = await setup(hass, hass_storage, book_with(kept=True))
    flows = hass.config_entries.options
    r = await flows.async_init(entry.entry_id)
    assert "spots" in r["menu_options"]
    r = await flows.async_configure(r["flow_id"], {"next_step_id": "spots"})
    assert r["step_id"] == "spots" and r["description_placeholders"]["spots"] == "None yet."
    r = await flows.async_configure(r["flow_id"], {"spot": "Kitchen Sink", "fixture": "f1", "within": 30,
                                                  "sensors": ["binary_sensor.sink_camera", "sensor.radar_moving_distance"]})
    assert r["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["spots"] == [{"spot": "Kitchen Sink", "fixture": "f1", "beyond": None, "within": 30.0,
                                       "sensors": ["binary_sensor.sink_camera", "sensor.radar_moving_distance"]}]
    fp = entry.runtime_data
    assert [(h.entity_id, h.within) for h in fp.hints.spots] == [("binary_sensor.sink_camera", None),
                                                                ("sensor.radar_moving_distance", 30.0)]
    assert fp.book.spot_fixtures == {"Kitchen Sink": "f1"}
    r = await flows.async_init(entry.entry_id)
    r = await flows.async_configure(r["flow_id"], {"next_step_id": "spots"})
    assert "**Kitchen Sink**: Hall Toilet, 2 sensors, within 30" in r["description_placeholders"]["spots"]
    r = await flows.async_configure(r["flow_id"], {"spot": "Fridge", "fixture": "f1", "beyond": 130, "within": 120,
                                                  "sensors": ["sensor.radar_moving_distance"]})
    assert r["errors"] == {"beyond": "beyond_past_within"}
    r = await flows.async_configure(r["flow_id"], {"spot": "Fridge", "fixture": "f1", "beyond": 120, "within": 160,
                                                  "sensors": ["sensor.radar_moving_distance"]})
    await hass.async_block_till_done()
    assert [(h.spot, h.beyond, h.within) for h in entry.runtime_data.hints.spots if h.within] == [
        ("Kitchen Sink", None, 30.0), ("Fridge", 120.0, 160.0)]
    r = await flows.async_init(entry.entry_id)
    r = await flows.async_configure(r["flow_id"], {"next_step_id": "spots"})
    assert "**Fridge**: Hall Toilet, 1 sensor, 120 to 160" in r["description_placeholders"]["spots"]
    r = await flows.async_configure(r["flow_id"], {"spot": "Fridge", "sensors": []})
    await hass.async_block_till_done()
    r = await flows.async_init(entry.entry_id)
    r = await flows.async_configure(r["flow_id"], {"next_step_id": "spots"})
    r = await flows.async_configure(r["flow_id"], {"spot": "Kitchen Sink", "sensors": []})  # no sensors: removed
    await hass.async_block_till_done()
    assert entry.options["spots"] == [] and entry.runtime_data.hints.spots == []


async def test_verify_uses_asks_about_the_least_sure_and_learns_each_answer(hass: HomeAssistant, hass_storage) -> None:
    """0.2.20: Configure -> Verify uses, one at a time, least sure first."""
    book = Book()
    now = dt_util.utcnow().timestamp()
    rng = random.Random(5)
    for i in range(60):  # two faucets that run alike, a kitchen's and a hall bath's
        start = now - 86400 * 5 + i * 3600
        flow, dur = 0.6 * GPM * rng.uniform(0.96, 1.04), 30 * rng.uniform(0.92, 1.08)
        room = "Kitchen" if i % 2 else "Hall Bath"
        book.add(Use(start=start, end=start + dur, flow=flow, peak=flow, volume=flow * dur / 60), {"room": room, "rooms": room})
    book.regroup()
    (faucet,) = book.fixtures.values()
    book.split_by_room(faucet.id)
    for i in range(3):  # three it can't tell: no room said
        start = now - 3600 * (i + 1)
        book.add(Use(start=start, end=start + 30, flow=0.6 * GPM, peak=0.6 * GPM, volume=0.3 * GPM), {})
    entry = await setup(hass, hass_storage, {"version": 1, "minor_version": 1, "key": f"{DOMAIN}.{ENTRY_ID}",
                                             "data": {"book": book.to_dict(), "history_done": True}})
    fp = entry.runtime_data
    flows = hass.config_entries.options
    r = await flows.async_init(entry.entry_id)
    assert "verify" in r["menu_options"]
    r = await flows.async_configure(r["flow_id"], {"next_step_id": "verify"})
    assert r["step_id"] == "verify" and r["description_placeholders"]["position"].startswith("1 of ")
    labels = [o["label"] for o in r["data_schema"].schema["choice"].config["options"]]
    assert labels[0].startswith("Yes, ") and labels[-3:] == ["Something else…", "Not a fixture (no water I know of)", "Not sure: skip it"]
    first = fp.book.to_verify(dt_util.utcnow().timestamp(), 10)[0][0]
    other = r["data_schema"].schema["choice"].config["options"][1]["value"]
    r = await flows.async_configure(r["flow_id"], {"choice": other})
    assert first.pinned and first.fixture == other.removeprefix("fid:")
    r = await flows.async_configure(r["flow_id"], {"choice": "skip"})
    r = await flows.async_configure(r["flow_id"], {"choice": "other"})
    assert r["step_id"] == "verify_other"
    r = await flows.async_configure(r["flow_id"], {"fixture": other.removeprefix("fid:")})
    while r.get("step_id") == "verify":
        r = await flows.async_configure(r["flow_id"], {"choice": "skip"})
    assert r["type"] is FlowResultType.ABORT and r["reason"] == "verified" and r["description_placeholders"]["count"] == "2"
    assert len(fp.verify_skipped) >= 1
    report = await hass.services.async_call(DOMAIN, "get_fixtures", {}, blocking=True, return_response=True)
    assert "habits" in report["fixtures"][0] and isinstance(report["to_verify"], list)


async def test_a_radars_distance_finds_its_own_target_sensor(hass: HomeAssistant, hass_storage) -> None:
    """0.2.21: a spot's distance sensor counts only while its target sensor, on its device, says someone's there."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.flowprint.core import distance_gate

    other = MockConfigEntry(domain="test")
    other.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=other.entry_id, identifiers={("test", "radar")})
    ents = er.async_get(hass)
    for domain, oid in (("sensor", "kitchen_radar_moving_distance"), ("sensor", "kitchen_radar_still_distance"),
                        ("binary_sensor", "kitchen_radar_moving_target"), ("binary_sensor", "kitchen_radar_still_target"),
                        ("binary_sensor", "kitchen_radar_target")):
        ents.async_get_or_create(domain, "test", oid, suggested_object_id=oid, device_id=dev.id)
    assert distance_gate(hass, "sensor.kitchen_radar_moving_distance") == "binary_sensor.kitchen_radar_moving_target"
    assert distance_gate(hass, "sensor.kitchen_radar_still_distance") == "binary_sensor.kitchen_radar_still_target"
    assert distance_gate(hass, "sensor.nowhere_distance") is None
    entry = await setup(hass, hass_storage, book_with(kept=True), options={
        "rooms": [], "appliances": [], "history_days": 0,
        "spots": [{"spot": "Kitchen Sink", "fixture": "f1", "within": 115.0,
                   "sensors": ["sensor.kitchen_radar_moving_distance"]}]})
    (h,) = entry.runtime_data.hints.spots
    assert h.gate == "binary_sensor.kitchen_radar_moving_target"
    assert "binary_sensor.kitchen_radar_moving_target" in entry.runtime_data.hints.entity_ids


async def test_a_fixture_is_deleted_and_renamed_on_its_device_page(hass: HomeAssistant, hass_storage) -> None:
    """0.2.24: Delete on a fixture's device page removes the fixture (its uses unsorted again); a name given there is
    the fixture's. The Flowprint and Other devices can't be deleted."""
    from custom_components.flowprint import async_remove_config_entry_device

    entry = await setup(hass, hass_storage, book_with(kept=True))
    fp = entry.runtime_data
    devices = dr.async_get(hass)
    toilet = find_device(devices, (DOMAIN, f"{ENTRY_ID}_f1"), ENTRY_ID)
    devices.async_update_device(toilet.id, name_by_user="Hall Bath Toilet")
    await hass.async_block_till_done()
    assert fp.book.fixtures["f1"].name == "Hall Bath Toilet"
    main = find_device(devices, (DOMAIN, ENTRY_ID), ENTRY_ID)
    assert not await async_remove_config_entry_device(hass, entry, main)
    assert await async_remove_config_entry_device(hass, entry, toilet)
    assert "f1" not in fp.book.fixtures and all(r.fixture is None for r in fp.book.records)


async def test_the_self_check_runs_on_asking_and_shows_on_the_health_sensor(hass: HomeAssistant, hass_storage) -> None:
    """0.2.28: flowprint.self_check runs the nightly check now; Flowprint Health says OK or what needs a look, and a
    new problem is announced."""
    entry = await setup(hass, hass_storage, book_with(kept=True))
    fp = entry.runtime_data
    assert hass.states.get("sensor.flowprint_health").state == "Not checked yet"
    out = await hass.services.async_call(DOMAIN, "self_check", {}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert out["findings"] == [] and hass.states.get("sensor.flowprint_health").state == "OK"
    fp.book.fixtures["f1"].kind = "faucet"  # a "faucet" holding flushes: no faucet runs that fast
    out = await hass.services.async_call(DOMAIN, "self_check", {}, blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert [f["check"] for f in out["findings"]] == ["faucet"]
    st = hass.states.get("sensor.flowprint_health")
    assert st.state == "1 problem" and st.attributes["findings"][0]["severity"] == "problem"
    from homeassistant.components.persistent_notification import _async_get_or_create_notifications

    notes = _async_get_or_create_notifications(hass)
    assert any(n["title"] == "Flowprint needs a look" for n in notes.values())


async def test_tuning_keeps_a_proposal_and_puts_back_last_nights_after_a_new_problem(hass: HomeAssistant, hass_storage) -> None:
    """0.2.29: flowprint.tune proposes, tries on a copy, keeps; a new problem the night after puts it back."""
    from custom_components.flowprint.engine.checks import Finding
    from custom_components.flowprint.engine.hints import FILL

    entry = await setup(hass, hass_storage, book_with(kept=True), options={
        "rooms": [], "appliances": [{"entity_id": "sensor.dw_power", "name": "Dishwasher", "on_above": 30.0,
                                     "within_s": 600.0}], "history_days": 0})
    fp = entry.runtime_data
    now = dt_util.utcnow().timestamp()
    rng = random.Random(9)
    for i in range(14):
        start = now - 86400 + i * 1800
        secs, flow = 70 * rng.uniform(0.85, 1.15), 0.6 * GPM * rng.uniform(0.94, 1.06)
        rec = fp.book.add(Use(start=start, end=start + secs, flow=flow, peak=flow, volume=flow * secs / 60),
                          {"sensor.dw_power": "on", FILL: "sensor.dw_power"})
        if i == 0:
            fp.book.taught(rec.id, name="Dishwasher", kind="appliance")
    out = await hass.services.async_call(DOMAIN, "tune", {}, blocking=True, return_response=True)
    assert [t["kept"] for t in out["tried"]] == [True] and "sensor.dw_power" in out["tuned"]
    assert fp.hints.fill_profiles["sensor.dw_power"][0][1] < 3.785  # (its own: narrower than 1 gal/min)
    assert "sensor.dw_power" in hass.states.get("sensor.flowprint_health").attributes["tuned"]
    fp.health["new_problems"] = 1
    fp.retune([Finding("meter", "problem", "the washer lost its water")])
    assert fp.tuning["fills"] == {} and fp.hints.fill_profiles == {}
    assert fp.tuning["log"][-1]["what"] == "put back"
