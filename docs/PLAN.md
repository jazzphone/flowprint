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
2. **Fixtures** (`engine/fixtures.py`, the book).
   - **Fingerprint.** A use's flow and duration on log scales: one unit is about 10% of flow or 25% of duration, so a
     step means the same for a faucet as for a shower.
   - **Candidates.** Uses that crowd together (mean shift over cells, six or more) are a candidate fixture, with a
     starting kind and name from its typical flow and duration ("Toilet 1", "Shower 2"). Regrouping keeps a
     candidate's id and name when it comes back in the same place.
   - **Joining.** A new use joins the nearest fixture within 2.5 of its spreads, or waits unsorted for the next regroup.
   - **Corrections.** Naming a fixture keeps it (confirmed); kept fixtures keep their uses through every regroup.
     Merging keeps each part it was made of, so splitting it later gives them back; splitting one part groups its uses
     again at half the bandwidth. A use moved by hand is pinned. An ignored fixture keeps its uses out of the way.
   - **Entities only for kept fixtures.** Two weeks of a real house make about twenty candidates, most of them a
     sliver of the water. Home Assistant gets entities for the fixtures a person keeps; candidates are for the review,
     biggest first.
   - **Hints** (`engine/hints.py`). Flow and duration can't tell two identical toilets apart, or an appliance's fill
     from a faucet; other sensors can. Each use records its context: the room most recently active, every room that
     turned active within 5 minutes before it (motion sensors turn on again while someone moves about, so a person in
     the room keeps it active; a light left on doesn't), and each appliance on or off.
   - **Crediting a room.** A use is credited to one of its active rooms: of those more typical of its fixture than of
     the house's uses (lift of 1 or more), the most recently active, else the most typical. A busy kitchen, active
     during many flushes, isn't credited with them.
   - **Suggestions.** A fixture whose uses come from two or more rooms (12% and 5 uses each) suggests a split by room;
     one mostly in one room (60%) suggests its name ("Kitchen Faucet"); one whose uses mostly start while an appliance
     runs (60%, three times the house's rate) suggests the appliance.
   - **Look-alikes.** Splitting by room makes fixtures with the same shape, named for their rooms. Among fixtures a use
     fits, it goes to the one its hints match best: its shape distance, how many uses each has, and each room active or
     not and each appliance on or off as each fixture's uses have them.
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
- **2026-11-29, step 2's grouping built.** On the same two weeks: about twenty candidates in 1.3 s, 95% of the water
  in them. Flushes are one tight candidate (flow and duration alone don't separate toilets), showers two, faucets a
  dozen small ones; the unsorted 5% are one-off long uses.
- **2026-11-29, hints built.** With the bathrooms', kitchen's and laundry room's motion, occupancy and lights: showers
  are 78-100% in one bathroom each, flushes credit to three bathrooms (and suggest a split by room) with 5% uncredited,
  the quick faucet uses and the small sips are the kitchen's (a sink, and a refrigerator's ice maker or dispenser).
  The washer's fills don't stand out: 7.5% of uses start while it runs, spread over candidates, so its fills look like
  other fixtures. An appliance that reports its own water use could be matched by volume instead.

## Testing

- The engine's tests use made-up traces built by `tests/traces.py`: a flush, a shower, a faucet, overlaps, the meter's
  settling ramp. No real household's readings are committed.
- `tools/replay.py` runs the engine over a Home Assistant history export (the REST API's
  `/api/history/period/...?minimal_response&no_attributes` or the recorder) and prints what it found. Real exports stay
  in `local/`, which git ignores.
