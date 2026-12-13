"""Flowprint: which fixture used the water, and is anything leaking, from one flow meter."""

from __future__ import annotations

import logging
import statistics
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LEAK_KINDS
from .core import Flowprint
from .engine import KINDS, FixtureError, accept_sure, apply, recheck, recommend

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SELECT, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type FlowprintConfigEntry = ConfigEntry[Flowprint]

FIXTURE = vol.Schema({vol.Required("fixture_id"): cv.string})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FlowprintConfigEntry) -> bool:
    fp = Flowprint(hass, entry)
    await fp.async_start()
    entry.runtime_data = fp
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_options_changed))
    entry.async_on_unload(hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, _device_renamed(hass, entry)))
    return True


def _fixture_of(entry: FlowprintConfigEntry, device: dr.DeviceEntry) -> str | None:
    """The fixture a device is ("<entry>_f7"); None for the Flowprint and Other devices."""
    for domain, ident in device.identifiers:
        if domain == DOMAIN and ident.startswith(f"{entry.entry_id}_") and (
                fid := ident.removeprefix(f"{entry.entry_id}_")) != "other":
            return fid
    return None


async def async_remove_config_entry_device(hass: HomeAssistant, entry: FlowprintConfigEntry,
                                           device: dr.DeviceEntry) -> bool:
    """(0.2.24) Delete, on a fixture's device page: the fixture goes and its uses are unsorted again (regrouped, they
    join what they fit, or crowd into a new candidate). The Flowprint and Other devices can't be deleted."""
    fp = entry.runtime_data
    fid = _fixture_of(entry, device)
    if fid is None:
        return False
    if fid in fp.book.fixtures:
        fp.book.remove(fid)
        fp.save()
        fp.changed(fixtures=True)
    return True


def _device_renamed(hass: HomeAssistant, entry: FlowprintConfigEntry):
    """(0.2.24) A fixture's device renamed on its page: the fixture takes the name (as flowprint.rename_fixture)."""

    @callback
    def renamed(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if event.data["action"] != "update" or "name_by_user" not in event.data.get("changes", {}):
            return
        device = dr.async_get(hass).async_get(event.data["device_id"])
        fp = getattr(entry, "runtime_data", None)
        if device is None or not device.name_by_user or fp is None or (fid := _fixture_of(entry, device)) is None:
            return
        fx = fp.book.fixtures.get(fid)
        if fx is None or fx.name == device.name_by_user:
            return
        try:
            fp.book.rename(fid, device.name_by_user)
        except FixtureError as err:
            _LOGGER.warning("Couldn't rename %s to %s: %s", fx.name, device.name_by_user, err)
            return
        fp.save()
        fp.changed(fixtures=True)

    return renamed


async def async_unload_entry(hass: HomeAssistant, entry: FlowprintConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_stop()
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: FlowprintConfigEntry) -> None:
    """Flowprint removed: its uses and fixtures go with it."""
    from homeassistant.helpers.storage import Store

    from .const import STORE_VERSION

    await Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()


async def _options_changed(hass: HomeAssistant, entry: FlowprintConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _runtime(hass: HomeAssistant) -> Flowprint:
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if isinstance(fp := getattr(entry, "runtime_data", None), Flowprint):
            return fp
    raise HomeAssistantError("Flowprint isn't set up")


def _register_services(hass: HomeAssistant) -> None:
    def correction(fn):
        async def handle(call: ServiceCall) -> None:
            fp = _runtime(hass)
            try:
                fn(fp, call.data)
            except FixtureError as err:
                raise ServiceValidationError(str(err)) from err
            fp.save()
            fp.changed(fixtures=True)

        return handle

    hass.services.async_register(
        DOMAIN, "rename_fixture",
        correction(lambda fp, d: fp.book.rename(d["fixture_id"], d["name"])),
        vol.Schema({vol.Required("fixture_id"): cv.string, vol.Required("name"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN, "set_kind",
        correction(lambda fp, d: fp.book.set_kind(d["fixture_id"], d["kind"])),
        vol.Schema({vol.Required("fixture_id"): cv.string, vol.Required("kind"): vol.In(KINDS)}),
    )
    hass.services.async_register(DOMAIN, "keep_fixture", correction(lambda fp, d: fp.book.confirm(d["fixture_id"])),
                                 FIXTURE)
    hass.services.async_register(
        DOMAIN, "ignore_fixture",
        correction(lambda fp, d: fp.book.ignore(d["fixture_id"], d.get("ignored", True))),
        vol.Schema({vol.Required("fixture_id"): cv.string, vol.Optional("ignored", default=True): cv.boolean}),
    )
    hass.services.async_register(
        DOMAIN, "merge_fixtures",
        correction(lambda fp, d: fp.book.merge(d["fixture_id"], d["other_fixture_id"])),
        vol.Schema({vol.Required("fixture_id"): cv.string, vol.Required("other_fixture_id"): cv.string}),
    )
    hass.services.async_register(DOMAIN, "split_fixture", correction(lambda fp, d: fp.book.split(d["fixture_id"])),
                                 FIXTURE)
    hass.services.async_register(DOMAIN, "split_by_room",
                                 correction(lambda fp, d: fp.book.split_by_room(d["fixture_id"])), FIXTURE)
    def live(fn):
        """A label or a lesson about the water running now: said at this moment."""
        async def handle(call: ServiceCall) -> None:
            fp = _runtime(hass)
            try:
                fn(fp, call.data, dt_util.utcnow().timestamp())
            except FixtureError as err:
                raise ServiceValidationError(str(err)) from err

        return handle

    hass.services.async_register(
        DOMAIN, "label_now",
        live(lambda fp, d, t: fp.label_now(d.get("fixture_id"), t)),
        vol.Schema({vol.Optional("fixture_id"): vol.Any(cv.string, None)}),
    )
    hass.services.async_register(
        DOMAIN, "teach",
        live(lambda fp, d, t: fp.teach(t, d.get("fixture_id"), d.get("name"), d.get("kind"), d.get("minutes"),
                                       d.get("appliance", False), announce=True)),
        vol.Schema({
            vol.Optional("fixture_id"): cv.string, vol.Optional("name"): cv.string, vol.Optional("kind"): vol.In(KINDS),
            vol.Optional("minutes"): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=240)),
            vol.Optional("appliance", default=False): cv.boolean,
        }),
    )
    hass.services.async_register(DOMAIN, "stop_teaching", live(lambda fp, d, t: fp.stop_teaching(t)))
    hass.services.async_register(DOMAIN, "forget_lesson", live(lambda fp, d, t: fp.forget_lesson()))
    def relabel(fp: Flowprint, d) -> None:
        """(0.2.39) With a name and no fixture: a new kept fixture, made from this one use (a tub filled once, which
        no lesson caught as its water started)."""
        if d.get("name") and not d.get("fixture_id"):
            fp.book.taught(d["use_id"], None, " ".join(d["name"].split()), d.get("kind"))
        else:
            fp.book.relabel(d["use_id"], d.get("fixture_id"))

    hass.services.async_register(
        DOMAIN, "relabel_use", correction(relabel),
        vol.Schema({vol.Required("use_id"): cv.string, vol.Optional("fixture_id"): vol.Any(cv.string, None),
                    vol.Optional("name"): cv.string, vol.Optional("kind"): vol.In(KINDS)}),
    )

    def accept_one(fp: Flowprint, d) -> None:
        fx = fp.book.fixtures.get(d["fixture_id"])
        if fx is None:
            raise FixtureError(f"no fixture {d['fixture_id']}")
        rec = recheck(fp.book, fx.id, fp.hints) if fx.confirmed else recommend(fp.book, fx.id, fp.hints)
        if rec is None:
            raise FixtureError(f"Flowprint has nothing to recommend for {fx.name}")
        apply(fp.book, rec)

    hass.services.async_register(DOMAIN, "accept_recommendation", correction(accept_one), FIXTURE)
    hass.services.async_register(DOMAIN, "remove_fixture", correction(lambda fp, d: fp.book.remove(d["fixture_id"])),
                                 FIXTURE)
    hass.services.async_register(
        DOMAIN, "accept_sure",
        correction(lambda fp, d: accept_sure(fp.book, fp.hints, [f.id for f in fp.book.fixtures.values()])),
    )

    async def regroup(call: ServiceCall) -> None:
        _runtime(hass).regroup()

    async def clear_leaks(call: ServiceCall) -> None:
        fp = _runtime(hass)
        kind = call.data.get("kind")
        for k in [kind] if kind else list(fp.leaks.active):
            fp.leaks.clear(k)
        fp.changed()

    async def self_check(call: ServiceCall) -> ServiceResponse:
        """The nightly self-check, now: what must stay true however Flowprint learns."""
        fp = _runtime(hass)
        return {"checked": dt_util.utcnow().isoformat(), "findings": [
            {"check": f.check, "severity": f.severity, "text": f.text, "fixture_id": f.fixture, "numbers": f.numbers}
            for f in fp.check()]}

    hass.services.async_register(DOMAIN, "self_check", self_check, supports_response=SupportsResponse.ONLY)

    async def tune(call: ServiceCall) -> ServiceResponse:
        """The nightly tuning, now: each proposal, tried on a copy, kept if no check is worse."""
        fp = _runtime(hass)
        tried = fp.retune(fp.check())
        return {"tried": [{"what": t.what, "before": t.before, "after": t.after, "kept": t.kept, "why": t.why,
                           "numbers": t.numbers} for t in tried], "tuned": fp.tuning.get("fills", {})}

    hass.services.async_register(DOMAIN, "tune", tune, supports_response=SupportsResponse.ONLY)

    async def get_fixtures(call: ServiceCall) -> ServiceResponse:
        return fixtures_report(_runtime(hass), call.data.get("recent", 5))

    hass.services.async_register(DOMAIN, "regroup", regroup)
    hass.services.async_register(DOMAIN, "clear_leaks", clear_leaks,
                                 vol.Schema({vol.Optional("kind"): vol.In(LEAK_KINDS)}))
    hass.services.async_register(
        DOMAIN, "get_fixtures", get_fixtures,
        vol.Schema({vol.Optional("recent", default=5): vol.All(int, vol.Range(min=0, max=100))}),
        supports_response=SupportsResponse.ONLY,
    )


def _recommendation(fp: Flowprint, f) -> dict[str, Any] | None:
    if f.ignored:
        return None
    if f.confirmed:
        rec = recheck(fp.book, f.id, fp.hints)
    elif fp.book.uses_of(f.id):
        rec = recommend(fp.book, f.id, fp.hints)
    else:
        rec = None
    if rec is None:
        return None
    return {"action": rec.action, "text": rec.text, "names": rec.names, "kind": rec.kind,
            "confidence": rec.confidence, "reasons": rec.reasons, "rooms": rec.rooms, "joins": rec.joins}


def fixtures_report(fp: Flowprint, recent: int = 5) -> dict[str, Any]:
    """Everything a review needs, in liters, L/min and seconds."""
    book = fp.book
    records = book.records
    total = sum(r.volume for r in records) or 1.0
    days = max(1.0, (max(r.start for r in records) - min(r.start for r in records)) / 86400) if records else 1.0
    today = fp.today_start()

    def use(r) -> dict[str, Any]:
        return {"id": r.id, "start": dt_util.utc_from_timestamp(r.start).isoformat(), "duration_s": round(r.duration),
                "flow_lpm": round(r.flow, 2), "volume_l": round(r.volume, 2), "room": r.context.get("room"),
                "pinned": r.pinned}

    out = []
    for f in book.fixtures.values():
        rs = sorted(book.uses_of(f.id), key=lambda r: r.start)
        vol_ = sum(r.volume for r in rs)
        out.append({
            "id": f.id, "name": f.name, "kind": f.kind, "kept": f.confirmed and not f.ignored, "ignored": f.ignored,
            "uses": len(rs), "uses_per_day": round(len(rs) / days, 1),
            "uses_today": sum(1 for r in rs if r.start >= today),
            "volume_today_l": round(sum(r.volume for r in rs if r.start >= today), 1),
            "flow_lpm": round(statistics.median(r.flow for r in rs), 2) if rs else None,
            "duration_s": round(statistics.median(r.duration for r in rs)) if rs else None,
            "volume_l": round(statistics.median(r.volume for r in rs), 2) if rs else None,
            "total_l": round(vol_, 1), "share": round(vol_ / total, 4),
            "rooms": [{"room": room, "share": round(share, 3)} for room, share in book.room_shares(f.id)],
            "recommendation": _recommendation(fp, f),
            "suggestions": [
                {"action": s.action, "text": s.text, "name": s.name, "room": s.room, "entity_id": s.entity_id}
                for s in book.suggestions(f.id, fp.hints)
            ],
            "recent": [use(r) for r in rs[-recent:]] if recent else [],
            # (0.2.20) when its uses come: shares by part of the day, weekday or weekend, and people home
            "habits": book.habits(f.id),
        })
    out.sort(key=lambda f: -f["total_l"])
    left = sorted(book.unsorted(), key=lambda r: r.start)
    return {
        "fixtures": out,
        "unsorted": {"uses": len(left), "total_l": round(sum(r.volume for r in left), 1),
                     "recent": [use(r) for r in left[-recent:]] if recent else []},
        "days": round(days, 1),
        "history": fp.history_status,
        "leaks": [{"kind": a.kind, "text": a.text, "since": dt_util.utc_from_timestamp(a.since).isoformat(),
                   "certain": a.certain, "fixture_id": a.fixture} for a in fp.leaks.active.values()],
        # what a person said a room has that no kept fixture is yet (Configure -> Rooms: what's in each room)
        "not_found": book.not_found(),
        # (0.2.20) the recent uses Flowprint is least sure of, least sure first, each with what it could be
        "health": fp.health,
        "to_verify": [{**use(r), "fixture_id": ids[0], "alternatives": ids[1:]}
                      for r, ids in book.to_verify(dt_util.utcnow().timestamp(), 10, skip=fp.verify_skipped)],
    }
