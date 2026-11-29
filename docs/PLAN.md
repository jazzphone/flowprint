# Flowprint build plan

Flowprint turns a whole-house flow-rate sensor into separate water uses, groups them into fixtures you name, and watches
for leaks. Everything runs inside Home Assistant, locally. This page is the plan and the record of decisions; the
[README](../README.md) is what Flowprint does.

## Shape

- **The engine** (`custom_components/flowprint/engine/`) is plain Python with no Home Assistant import: readings in,
  uses, fixtures and leaks out. Everything that decides something lives here and is tested here, in milliseconds.
- **The integration** (`custom_components/flowprint/`) is the thin Home Assistant side: a config flow, a listener on
  the flow sensor, storage, entities, events and services. It decides nothing the engine could.
- **The review** lives in Mantel's Water page and Settings, in Mantel's own repository. Mantel reads Flowprint's
  entities and calls its services; Flowprint never depends on Mantel.

## Units

The engine works in liters per minute, liters and seconds, whatever the sensor reports. The integration converts on the
way in and shows results in Home Assistant's unit system (gallons in the US).

## Steps

1. **Uses** (the splitter). Readings in, uses out:
   - **Even samples.** The Droplet sends a report about every 4 seconds, often carrying 2-3 samples stamped within
     milliseconds of each other, and Home Assistant records only changes. The splitter spreads a report's samples one
     second apart and holds a value until the next change, giving one sample a second.
   - **Runs.** A run is a stretch of non-zero flow, from the first non-zero sample to the next zero.
   - **Settling.** The meter smooths its own readings. After a valve closes it drops quickly, then ramps down at about
     0.04 L/min each second toward the new flow (zero, or the uses still running). The splitter treats that ramp as the
     close that caused it: the flow is already at the new level, and the ramp's water belongs to the use that ended.
   - **Steps.** Within a run, the flow is cut into level stretches (binary segmentation). A rise is a use starting, a
     fall a use ending; a rise ramped over a few seconds is one step.
   - **Pairing.** Each fall closes the open use whose flow it matches best, so a flush on top of a running faucet is
     two uses. A fall much smaller than any open use is that use being turned down, not closing, and a rise under
     1.2 L/min while a use runs is it turned up. At the run's end every open use closes.
   - **Small runs.** A run with no stretch as high as a step (a quick sip the meter's ramp swallows) is one small use,
     as the meter drew it.
   - **Volume.** Each second's water is shared among the uses open then, in proportion to their flows. The uses' liters
     add up to the meter's for the run (a test keeps it so).
2. **Fixtures.** Each use gets a fingerprint (flow, duration, volume, how it starts and ends, time of day). Similar
   fingerprints group into candidate fixtures, and a new use joins the nearest fixture or starts a candidate. Named
   fixtures, merges, splits and relabels are kept and the grouping learns from them. Optional hint sensors (an
   appliance's state, a room's motion or lights) are part of the fingerprint, to tell look-alikes apart.
3. **Leaks.** Continuous flow (never zero for hours), repeated refills (the same small use again and again, a toilet
   flapper), too long (a use well past its fixture's usual), unusual (a large use at night or while everyone is away).
   Each is a binary sensor; an optional valve closes on a certain leak.
4. **The integration.** Config flow (the flow sensor, hint sensors, leak settings), a state listener feeding the
   engine, `.storage/flowprint` for fixtures and recent uses, a backfill from the recorder on first setup so fixtures
   appear on day one, entities per fixture (uses today, volume today, last used, running), a `flowprint_use` event per
   use, and services (rename, confirm, merge, split, relabel, ignore).
5. **Packaging.** HACS (`hacs.json`), GitHub Actions running the tests, hassfest and the HACS check, releases.
6. **Mantel.** The Water page shows fixtures; Settings -> Water reviews them (each fixture's flow drawn small, recent
   times), all through Flowprint's services. Built in Mantel's repository under its rules and design spec.

## Progress

- **2026-11-29, step 1 built.** Replayed over 14 days of a Droplet's history (30,055 readings, 758 runs, 0.25 s), the
  splitter found 1,203 uses, and their gallons equal the meter's. Toilet flushes stand out: about 3 gal/min for about
  32 s, around 1.6 gal, with distinct flows that may be different toilets. Busy sink sessions still split
  into a few overlapping uses; the fixture step decides how much that matters.

## Testing

- The engine's tests use made-up traces built by `tests/traces.py`: a flush, a shower, a faucet, overlaps, the meter's
  settling ramp. No real household's readings are committed.
- `tools/replay.py` runs the engine over a Home Assistant history export (the REST API's
  `/api/history/period/...?minimal_response&no_attributes` or the recorder) and prints what it found. Real exports stay
  in `local/`, which git ignores.
