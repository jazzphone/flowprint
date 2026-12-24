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
   - **Appliances.** A running sensor, a machine state, or a power sensor above a threshold. A power sensor counts as
     on when it was above its threshold within 10 minutes of the start: a machine filling may draw little power
     between its heating and its pumping.
   - **Suggestions.** A fixture whose uses come from two or more rooms (12% and 5 uses each) suggests a split by room;
     one mostly in one room (60%) suggests its name ("Kitchen Faucet"); one whose uses mostly start while an appliance
     runs (60%, and a binomial z-score of 4 over the house's rate: a washer-dryer runs for hours, so it is on during
     many of the house's uses) suggests the appliance.
   - **What hints can't do.** Two sinks in one room that run alike stay one fixture unless something tells them
     apart (a sensor per sink, or different flows).
   - **Look-alikes.** Splitting by room makes fixtures with the same shape, named for their rooms. Among fixtures a use
     fits, it goes to the one its hints match best: its shape distance, how many uses each has, and each room active or
     not and each appliance on or off as each fixture's uses have them.
3. **Leaks** (`engine/leaks.py`). Five checks, each an alert the integration makes a binary sensor:
   - **continuous**: the flow hasn't reached zero for an hour; certain at two hours (when a shut-off valve may close).
   - **low_flow**: a trickle under 0.25 gal/min that hasn't stopped for 30 minutes.
   - **too_long**: the flow has held at one level longer than anything in the house runs at that flow: 3 times the
     usual long duration of the fixtures at that flow, 1.5 times the longest use the house has had at it, and at least
     15 minutes. Checked live, from the splitter's view of the open run (`Splitter.live`).
   - **refills**: four alike uses in six hours at fairly even gaps, none with a room active or an appliance running
     (a toilet flapper). Uses of a fixture a person kept as something other than a toilet don't count, so naming the
     ice maker quiets it.
   - **unusual**: 5 gallons or 10 minutes in the quiet hours (midnight to 5, the house's time) or while away, with no
     appliance running, and not a kept appliance or irrigation fixture.
   The flow checks end when the water stops; refills and unusual hold 12 hours or until cleared.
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

- **2026-11-29, power hints and leaks built.** The laundry circuit's power (above 100 W) names two candidates as the
  washer's fills: 69 quick 0.43 gal fills (99% while it runs) and 30 longer 2.4 gal ones (93%); at night they come
  with no room active. The dishwasher circuit shows its runs cleanly but little water during them: its fills are
  small, slow uses. Replayed as if live over the two weeks, the leak checks raise nothing once the house's own long
  uses count (a low-flow shower had looked too long before it had a fixture). With five leaks planted in quiet
  stretches of the real readings, they catch a flapper (refills), a drip (low_flow), a night fill (unusual) and a hose
  (too_long at 15 min, continuous at 60); a toilet running 25 minutes by day at a shower's flow is caught only as
  continuous at an hour.
- **A steady flow isn't the meter's ramp.** A flow that held perfectly still to the end of its run (a drip) had been
  taken for the meter's ramp down and flattened to nothing. Now a ramp must fall, and a still lead-in of more than a few
  reports is kept as flow.

- **2026-11-29, the integration built (0.1.0).** Setup in four screens (the flow sensor; rooms suggested from areas that
  have water; appliances, a power sensor asking its watts; leak alerts and the history to learn from). Configure adds
  the review: each candidate in turn with its uses, flow, rooms and the hints' suggestion, kept and named, split by
  room, or put out of the way. Each kept fixture is a device (uses today, water today, last used); the Flowprint device
  has the five leak sensors, the last use, water today, fixtures to review and a button to clear the alerts. Events
  `flowprint_use` and `flowprint_leak`; actions for every correction and `get_fixtures` for a review elsewhere (Mantel).
  The history is read from the recorder once, at setup. The icon is in `brand/` (Home Assistant 2026 reads a custom
  integration's own icon there); its source is `docs/icon.svg`. Tested in Home Assistant's own test harness
  (`tests_ha/`, 13 tests) and on GitHub (hassfest, HACS, both test suites).

- **0.1.1, setup's suggestions.** On a real house, setup suggested 48 room sensors, many of them noise: the garage,
  cars' "user present", cameras, radar targets, watches, a washer's drum light. Now it suggests motion and occupancy
  sensors and lights in areas with water (the garage no longer counts), matching whole words: never a camera's,
  radar's or watch's, an indicator light or a machine's own part (a room named Laundry still counts). Appliance names
  match whole words too ("office" has "ice" in it). That house's 48 became 30, every one a person's room sensor.

- **0.2.0, surer recommendations.** A person reviewing should be able to click straight through the sure ones.
  - **Hot water** (`hints.py`): a tank water heater's temperature (the lower tank shows it best) drops while hot water
    is drawn. A use's drop per liter, read 10 minutes after it ends, says hot, warm or cold. On a real house showers
    dropped the lower tank 19-34 °F (every one at least 1 °F a gallon), flushes about 0.2 °F; it is judged across a
    fixture's uses, as single small uses are noisy.
  - **Exhaust fans** count as room sensors, up to 10 minutes after the start (a fan is often switched on, or turned on
    by the humidity, into a shower), and are kept apart (`fans`) as their room's strongest evidence: on that house the
    showers ran with their bathroom's fan 90-100% of the time, toilets and faucets 5-15%.
  - **Recommendations** (`recommend.py`): one per candidate, whole: keep (named for room and kind), split by room
    (naming every result), add to a kept fixture of that name, or an appliance; with a confidence (high, medium, low)
    from the evidence and reasons in a person's words. The review accepts every sure one at once, then the rest one by
    one. On that house a fresh install gets 9 of 16 candidates sure (85% of the water), and accepting them makes the
    same 11 fixtures the owner had named by hand.
  - **Power scan** (`power.py`): every power sensor's 5-minute peaks (Home Assistant's statistics) against the uses:
    a sensor on for most of one fixture's uses, far beyond chance (z of 4), is its machine. Of a house's 18 circuits
    plus its panel's, it found exactly the laundry and dishwasher circuits, with their watts.
  - **Reread**: when the hint sensors change, their history is read again for the uses kept, so new sensors count at
    once.
  - Fixtures' devices get no suggested area: their names carry the room, and Home Assistant would put the area in
    front of the entity ids again.

- **0.2.1.** The power scan matches only fixtures a machine could be (not toilets, showers or baths) and skips water
  heaters' power: on a real house it had offered the water heater (it runs with every shower) and a bedroom's circuit
  (with the guest toilet). Removing Flowprint deletes its stored uses and fixtures.

- **0.2.2.** The review's sure list is worked out in the order it will be done, on a copy of the book: two
  candidates that are one kitchen faucet read "Keep it as Kitchen Faucet", then "Add it to Kitchen Faucet", not
  "Keep it as Kitchen Faucet" twice.

- **0.2.3.** Kept fixtures are checked again (`recheck`, Configure → Check kept fixtures): remove one with no uses
  left; add one an appliance follows to that appliance's fixture, or rename it for it; rename one still named for its
  shape for its room, or add it to the kept fixture of that name; move another room's uses out of a room-named fixture
  to that room's own (on a real house, 54 kitchen uses had landed in a bathroom faucet that runs the same way). A
  fixture named for a room is never merged into another room's. `remove_fixture`. **Other**: a device for everything
  not in a kept fixture, so the kept fixtures and Other add up to the meter. The day's water and uses are totals reset
  at midnight (state class total, last reset the day's start), not totals that only rise: a use regrouped to another
  fixture during the day lowers one, and the Energy dashboard must take that as less water, not as a meter reset.

- **0.2.4, hands washed after a flush.** A use that starts while a kept toilet refills, or within 3 minutes after, is
  marked with that toilet's room (`after`) and credited to it ahead of the motion sensors. On a real house 103 uses in
  two weeks were hand-washing right after a flush (76 in the main bathroom); 29 of them had landed in the kitchen
  faucet, which runs the same way. Re-check moves such uses to the room's own fixture once they're 10 or more (or 12%),
  and offers a new fixture of that kind for a bathroom with a kept toilet and none of its own once 5 follow its flushes.
  A use right after a flush isn't unattended (no refills alert).

- **0.2.5.** A toilet, shower or bath is only ever named for a bathroom: a room whose name says so, or one with one
  already kept. A real house's review had recommended "Keep it as Kitchen Toilet" (high) for 19 kitchen uses at a
  toilet's flow and length: the kitchen faucet run full. Such a candidate is now a faucet (kitchen, laundry, utility
  rooms) or other, never more than medium, and says why; a split by room leaves out rooms that aren't bathrooms.

- **0.2.6, for dashboards.** The water sensors carry what a dashboard draws, as attributes left out of the recorder:
  the house's Water today has today's water by hour and kind, today's fixtures and a usual day; each fixture's (and
  Other's) has its kind, room, uses today, its last 7 days, its usual use and its recent uses (`report.py`). Mantel's
  Water page reads them.

- **0.2.7, rooms measured.** Every room signal a real house had was scored against two weeks of its uses whose room
  was known some other way (hands washed just after a kept toilet's flush, the kept toilets and showers):
  - Motion and occupancy were the same ceiling motion sensors, the occupancy ones only held longer: switching one for
    the other changes nothing. An Apple Watch's room (Bermuda) put no one in a bathroom or the kitchen for 97% of the
    faucet uses. A water heater's "hot water %" moved 17 times a day: too coarse.
  - A short use's room is now the room someone **left** just after it (its motion began within 5 minutes before and
    stopped within 3 after the end; the earliest stop), failing that the latest start as before: hand-washes in the
    flush's room 16 of 42, from 14. Most misses were a sensor that had gone off before the washing ended: a ceiling
    sensor doesn't see someone standing at a sink.
  - **Bathroom humidity** rose 5 points or more for 37 of 38 showers, in their bathroom only. A long use whose
    humidity rose in one bathroom is credited to it.
  - A short use right after a flush is a hand-wash only if it isn't put with an appliance: on that house 21 of 66
    were the washer's fills. Whether an appliance was *running* said too little (a washer-dryer's circuit was on for
    63% of uses, the refrigerator's for 84%).
  - Corrections: `flowprint_use` says the other kept fixtures the use fits as well, a blueprint asks on a phone which
    one it was, and each fixture's recent uses carry their ids for `relabel_use`.
  - **Running now**: a select whose option is the likeliest kept fixture for the water running now (`guess_live`: its
    flow so far, ruling out fixtures whose uses would have ended by now, and the room hints), and the fixture a person
    picks, which labels the use when it ends (or the use that ended in the last 5 minutes). **Teaching**: run one
    fixture on its own and Flowprint learns that use as it (a new kept fixture from a name), an appliance's fills for
    as long as it's taught. Every label is a use whose fixture is known: it's kept there, and its shape and hints count
    for that fixture from then on.

- **0.2.8, what's in each room.** Setup and Configure ask, room by room, how many toilets, showers, baths, sinks and
  water appliances each has (a guess from its name first). `Book.may_have(room, kind)` answers from that, else from
  the room's name as before: credited rooms, splits, names and rechecks keep to it, and a toilet's shape is re-kinded
  only when none of its main rooms can have a toilet. `not_found` lists what a room was said to have that no kept
  fixture is yet. On a real house, two facts alone (a bathroom that's only a sink, a laundry room with no sink) moved
  7 of a toilet's flushes back to its own bathroom and 14 kitchen faucet uses out of the laundry room.

- **0.2.9.** What's not found yet is shown: on Configure's review (and when there's nothing to review), and **Teach a
  fixture** in Configure's menu lists it first, then the kept fixtures; picking one waits for the water as
  `flowprint.teach` does, and changes nothing in the settings.

- **0.2.10, teaching walked through.** Configure → Teach a fixture shows the meter's reading each second: turn it on
  (the usual way, not full open), a countdown (15 s for a sink, 45 s for a shower or a bath; a toilet: one flush), turn
  it off, then what it learned and **was that you?** -- *forget it* undoes the lesson (`forget_lesson`). A lesson takes
  only water that started after it, and learns a fixture's flow with a wide range of lengths (a sink about 5 s to 3
  min), not the countdown's length. On the house the first lesson took someone else's water that started first.

- **0.2.11.** A lesson starts when the flow rises 0.4 L/min above the lowest the meter read since it began, not only
  when water starts from nothing: on the house the meter was still easing off from someone's sink (it never read 0)
  when the shower went on, so 0.2.10 waited for a start that never came. The use learned is the biggest that began
  from the rise.

- **0.2.12.** The walk-through's screen moves on: each one-second tick shows the same step again with a fresh task and
  the new reading, which Home Assistant tells the page about. 0.2.10-0.2.11 sent a "done" back to the same step, which
  changes no step, so the page was never told and stayed on its first frame (the house, twice). A test now drives the
  flow only as the page does, when Home Assistant says it changed.

- **0.2.14, after a shower.** A short use within 10 minutes after a kept shower or bath ends is credited to that
  bathroom when it shows activity or no room does (20 of 24 such uses on the house had the shower's bathroom active; 17
  more uses credited to their bathroom). No hot or cold is said for a use within 15 minutes after a draw of 19 L or more:
  the tank is recovering, its heater on, and read the sink just after a shower as cold (26 of 43; 76 of 790 faucet uses
  now say nothing). An exhaust fan left running and humidity already high were checked and mislead nothing (a fan counts
  only switched on around a use, humidity only as a rise, and only for long uses). Only appliances set up now are
  recommended (a removed dehumidifier's key, left in older uses, had been offered as a faucet's name). The kept uses are
  reread once for the new rules (CONTEXT_VERSION).

- **0.2.15.** A lesson ends when its water has settled back near where the meter stood before it (within a fifth of
  its rise, held 12 s without falling further), not only when the meter reads 0: on the house it read 0.1 gal/min
  after the water was off, and the lesson never ended. The splitter cuts the use there (`Splitter.cut`) and goes on with
  what still flows as a run of its own; a flow still falling is the meter's fade, which ends at 0 as before. A machine
  that draws no water (a dehumidifier) is never an appliance hint: not suggested, not in the power scan, and skipped if
  picked (on the house its power ran with a third of the uses by chance, and was recommended as a faucet's name).

- **0.2.16.** Teach a fixture has **Something else…**: a room, a name and a kind, for a fixture Flowprint has no name
  for yet (a fridge's dispenser). Each room's inventory takes its **other water fixtures** by name (`others`); each is
  not found yet until a kept fixture has its name. A new fixture's lesson **adopts** the unnamed group it fits when most
  of that group's uses are in its room (`Book.lookalikes`, `ADOPT_ROOM_SHARE`): the group takes the name and keeps its
  uses, and forgetting the lesson unnames it again. A kept fixture of that room it fits is its **look-alike**: the
  last screen asks to keep them apart or make them one (`lesson_same`, a merge). On the house's book a dispenser
  taught at 0.25-0.55 gal/min runs like Kitchen Faucet, whose uses smear from 0.1 to 2.7 gal/min with no peak of
  their own, and its next uses still go to Kitchen Faucet (the one used more, with the kitchen's hints behind it).
  Capping the use count's pull didn't change that, and moved 230 of the house's uses: not done. What would tell them
  apart is where someone stands (the sink camera's own sensor, not the kitchen's), or uses labeled on Running now.

- **0.2.17.** **Repeated refills** found the house's leaking toilet: 0.14 gal every ~10 minutes, starting 10-40 minutes
  after the Master toilet's flushes (its flapper not sealing), 30 a day on 2026-11-30 -- and never alerted: the top-ups
  had been kept as "Faucet 2" (a kept faucet excused them), the fridge's circuit was always "on" (so never
  unattended), a room was active for a third of them, and the meter showed some as a 90 s trickle, not alike in shape.
  Now alike by volume (within 35%, at most 0.5 gal and 200 s), REFILLS 5 within 3 hours at even gaps (median 4-90
  minutes), at most half with a room active, no machine counted; only a kept appliance, small use or other (or an
  ignored fixture) excuses; the alert names the kept toilet that flushed last in the hour before. On the house's 15
  days: six alerts, each after a toilet's flush (five the Master's). **An appliance's own water meter**
  (`MeterHint`): a sensor on a picked appliance's device with device class water and total_increasing, found from
  the registry. Each rise claims the uses since the reading before (20 minutes at most, and 2 before), 0.25 gal or
  more, biggest first, up to the rise and a tenth, never a pinned use or a kept toilet's, shower's or bath's
  (`meter_claims`); a claimed use is the meter's kept appliance (`Book.meter_fixture`: the one holding most of its
  claims), whatever its shape. On the house the washer-dryer's rinse fills (2.5 gal/min, 2 minutes) had been the
  kitchen faucet's: 25 of its 33 gallons on 2026-11-30; replayed, the claims came within ~10% of what the washer
  counted each day, and the faucet's day fell to 7.8 gal. CONTEXT_VERSION 3 rereads the kept uses once with it.

- **0.2.18.** **Spots** (`SpotHint`, options `spots`): a place in a room where one fixture is, its fixture, and the
  sensors that say someone is there -- a binary sensor (a camera's zone) or a distance (a radar's, within so far; 0
  is no target). A use's context says the spots someone was at from 30 s before its start to its end (`spots`) and
  those a distance sensor read no one at the whole time (`spots_empty`; a sensor not reporting says nothing). Scored
  like rooms, but only over a fixture's uses that had word of the spot (its uses from before the sensors would
  otherwise all count as "no one there"). And a rule: a use whose spot was empty isn't the spot's fixture's when it
  fits another (`_spot_kept`), else it stays. Why: the house's fridge dispenser runs at the kitchen faucet's flow,
  and the faucet's 640 uses outweigh a taught dispenser's one; the sink camera's zone fired around only 34% of the
  faucet's uses (2026-11-29/30), so its silence can't rule the sink out, and a presence radar beside the sink can.

- **0.2.19.** **Check kept fixtures kept offering the same moves.** Accepting "Move its Master Bathroom uses to Master
  Bathroom Faucet" moved those uses unpinned and copied every part of the fixture they left onto the one they joined;
  the next regroup sorted them back by shape (the two faucets now the same shape), and the move was offered again --
  with Master Bathroom Faucet offering the reverse. On the house's book, accepting every offer five rounds running grew
  the kitchen faucet to 225 parts and a bedroom bathroom's faucet to 1,229, and never stopped. Now a move pins the uses it
  moves, adds a part only for moved uses the target doesn't fit, and each regroup drops a kept fixture's parts within
  MODES_MERGE of one before them and those none of its uses is nearest to (`_prune_parts`: no use's distance
  changes). Replayed: three moves the first round, then at most one a round among the upstairs bathroom faucets, whose
  motion sensors overlap, settling to none.

- **0.2.20.** Three ways Flowprint learns more by itself. **The use's room settles look-alikes** (`_room_kept`): of
  kept fixtures of one kind, each named for a room, that a use fits, the one named for its room (a flush just before,
  the one humid room for a long use, else the room someone was in) -- as it comes in, not pinned; the other stays an
  alternative. On the house's book it moved 113 of 1,431 uses (53 kitchen-faucet uses with someone in the Master
  Bathroom to its faucet) and one of Check's three standing moves went away. **Habits** (`Hints.habits`): part of the
  day (night 0-5, early 5-8, morning 8-12, afternoon 12-17, evening 17-21, late 21-24), weekday or weekend, people
  home (every person.*), as hints scored like any other; replayed they moved 35 uses, and say the dishwasher runs in
  the evening (78%), both showers early and in the morning, the kitchen sink in the afternoon and evening. **Verify
  uses** (`Book.to_verify`, Configure): the recent uses another kept fixture scores within VERIFY_GAP (2.0, about 7
  to 1) of the chosen one, least sure first, ten a visit; each answer pins the use (active learning). On the house:
  362 of 1,306 uses in 14 days were that unsure, mostly sinks between the kitchen and the bathrooms.

- **0.2.21.** A spot's distance counts only while its own target sensor says someone's there (`SpotHint.gate`, found
  on its device: "..._moving_distance" pairs with "..._moving_target"): the house's kitchen radar kept its last
  distance after its target went (89 in, the sink, with "moving target: clear"). Gated, a target off the whole time is
  no one at the spot. Measured there: the sink 89 in from the radar, the fridge's dispenser 140-144 in; the spot is
  within 115 in.

- **0.2.22.** A spot's distance is a range (`SpotHint.beyond`, "from" .. "up to"), so one radar can say two spots: the
  house's kitchen radar reads the sink at 48-89 in and the fridge's dispenser at 140-144 in; its spots are Kitchen
  Sink 40-100 and Fridge 120-160 (wider than measured: the radar's readings jump in 0.75 m steps). A reading in
  neither range, with its target detected, is no one at either spot.

- **0.2.23.** A use an appliance's own meter didn't count isn't that appliance's (`_meter_kept`): the meter counts all
  its water. Claimed by 0.2.17, the house's washer-dryer had 413 uses and took toilet flushes a little like its fills
  with the washer idle (six one evening, the Master toilet's day down to one flush). Replayed: Laundry 413 -> 223 (its
  claimed uses, exactly), the Master toilet 69 -> 135.

- **0.2.24.** A fixture's device page has **Delete** (`async_remove_config_entry_device`: the fixture goes, its uses
  unsorted; not the Flowprint or Other device), and a name given there is the fixture's (a device-registry listener
  on `name_by_user`, as `rename_fixture`). The owner asked to delete "Faucet 2" (the Master toilet's top-ups) and
  found no way in the UI but an action.

- **0.2.25.** An appliance's own hint settles it (`_appliance_kept`; the kept appliance named as the hint is): off, a
  use isn't its; on, a use that fits it is its, over the other fixtures it fits. The house's dishwasher ran 6:33-7:43
  PM on 2026-11-30 and its fill at 7:25 (0.05 gal/min for 209 s, its usual shape) went to the kitchen faucet: 634
  uses over its 9. Replayed: the dishwasher 6 -> 13 uses. (The meter shows little of a dishwasher's water: 0.1-0.3 gal
  a fill, a few fills a run.)

- **0.2.26.** **An appliance's fills, by its power's dips** (`Hints.fills`, a later hint `fill`): a machine fills
  with its heater and pump off, so its power dips. A use that runs like a fill (0.35-1.0 gal/min, 30-150 s) as the
  power dips for 90 s-10 min inside a run, or as a run starts (on after 10 minutes off, on for half the next 8), is
  that appliance's fill (`Book._fill_fixture`, `settle_fill`), ahead of another appliance's meter claim. And an
  appliance whose fills its power shows gets a use at sink flow only that way: the rest of a run's water is someone
  else's (only a trickle under 0.35 gal/min joins it by running). Why: the house's dishwasher fills at 0.55-0.83
  gal/min for 55-94 s, like a sink, in every one of its 13 dips of 2-3 minutes (five runs, 2026-11-25..30); the
  "trickle" it had learned (0.07 gal/min for 4 minutes) was a split-off sliver, and its fills were the kitchen
  faucet's (a few the washer's meter had claimed). Replayed: the dishwasher 0-0.5 -> 1.3-3.7 gal a day (one run each;
  6.0 on a day of two). CONTEXT_VERSION 4 rereads once.

- **0.2.27.** Two fixes after 0.2.26's reread on the house. **What every use's placing asks alike is worked out once a
  regroup, never kept across one** (`Book._memo`): 0.2.23 cached the meter's appliance by the count of uses, so after
  the reread's new contexts it stayed "none", and the dip rule then took the washer's sink-flow uses away: Laundry 228
  -> 28, the kitchen faucet's day 8 -> 41 gal. **No use faster than a faucet can run is a faucet's**
  (`FAUCET_MAX_LPM`, US law's 2.2 gal/min and a tenth): while the washer's uses were loose, the faucets took flush and
  fill shapes and kept them (a bedroom bathroom's sink, with no toilet, had 24 uses at 2.5-3 gal/min). Replayed on the
  house's book: Laundry 228, the toilets 136 / 32 / 30 again, 38 of 243 flush-shaped uses still a faucet's (1.8-2.4
  gal/min, where a fast faucet and a slow toilet meet).

- **0.2.28.** **The self-check** (`engine/checks.py`): what must stay true however Flowprint learns -- an appliance
  that counts its own water holds what its meter counted (day by day, within 0.7-1.3) and only that; no faucet faster
  than a faucet runs; no appliance's water from while it was off; a toilet, shower or bath only in a room with one,
  and few flush-shaped uses at a sink in a room with no toilet; no sprawl (24 parts); a night's regroup moves under
  10%; under 15% of the water in no kept fixture. It runs every night after the regroup (a new problem is a
  notification; the Health sensor lists every finding), on asking (`flowprint.self_check`), in the tests
  (`tests/test_checks.py`), and on a house's own book kept in `local/` (`tools/check_book.py`,
  `tests/test_house_replay.py`, skipped where there is none). Replayed with 0.2.26's bug put back, the house's book
  fails it nine ways ("220 of the 228 uses Laundry's meter counted are elsewhere", each day short of the washer's
  own count); with today's code it passes, one thing to watch (a bedroom bathroom's sink holds 8 flush-shaped uses).
  Each meter's days are counted (`meter_days`, stored) as it reads, and again from its history on a reread.

- **0.2.29.** **Flowprint tunes its own numbers, within its checks** (`engine/tune.py`). Each night after the
  self-check it proposes its hand-set numbers again from the house's own uses, inside limits it never leaves; tries
  each on a copy of the book (regrouped); keeps it only if no check is worse there; and puts last night's change back
  if a new problem follows (within 30 hours). First: each appliance's own fill shape (`Hints.fill_profiles`), from
  its fills, the 5th-95th percentile a fifth wider, once it has 10. On the house: the dishwasher 0.35-1.00 gal/min,
  30-150 s -> 0.43-1.04 gal/min, 46-131 s (4 of its 34 fills no longer one), every check holding. Never tuned: a
  person's settings, and what the checks hold. The Health sensor shows what it tuned and its last tries;
  `flowprint.tune` runs it now; `tools/check_book.py` prints what a house's tuning would do.

- **0.2.30.** The tuning takes on **Repeated refills** (`tune_refills`): one top-up fewer to alert (never under 4), a
  bigger or longer top-up or a longer gap when the house's own episodes come near the limit -- only ever sharper,
  never narrower, each step replayed over the book (`refill_episodes`) and kept only if every episode still alerts and
  at most one more does. Why not narrower: the house's six episodes (49 top-ups) were all one toilet's, 0.13 gal,
  under 101 s; fitted to them (0.37 gal, 140 s, gaps up to 69 minutes) the check would have gone deaf to another
  toilet's bigger top-ups -- and replayed at four top-ups, the guest toilet's looked like 0.41-0.45 gal every ~33
  minutes (11-15, 11-26). On the house tonight: 5 -> 4 tried and not kept (an episode lost, two more alerts).

- **0.2.31.** What one day on the house showed (2026-12-01):
  - **A turned-down shower kept running.** A shower started at 4.0 gal/min and turned down to 1.4 for eight minutes;
    the fall was within MATCH of its own flow, so the splitter closed it, and the eight minutes, with no open use to
    hold them, went to a 40 s use (13.7 gal: 20 gal/min). A fall that leaves water flowing that no open use accounts
    for (KEEP_SHARE of the closed use's flow or more, held HOLD_S) is now a turn-down. The book had 26 such uses since
    11-15 (59 gal); they stay as they were, the uses to come are split right.
  - **A leak's top-ups are no fixture's.** A toilet topped itself up every 4-5 minutes for eight hours, each a 30 s
    trickle and 0.18 gal; a hundred went to a bedroom bathroom's faucet (shaped like its rinses, 6-7 uses a day became 111), and
    the alert, from no flush it could see, named the faucet. While a Repeated refills episode runs, its top-ups (and
    the other half of one the meter cut in two, COMPANION_S) are marked (REFILL), go to no fixture and make none; the
    episode ends after STOP_GAPS of its gaps with none, and the kept toilet that flushed just before is named: on the
    house, the Master's at 5:28 PM, as in seven of its eight episodes since 11-15.
  - **A meter may claim a kept shower's use when its bathroom was empty.** Two of the washer's 5.4 gal fills ran like
    a short shower and went to the Master's while the house's sensors had people upstairs; the shower's uses were
    never claimable, so the washer's meter couldn't take them back (Laundry 4.6 gal of the 20.2 it counted). A kept
    toilet's never are; a shower's or a bath's are unless someone was in its bathroom (motion or humidity) or no room
    said. CONTEXT_VERSION 5 rereads the uses once with it.
- **0.2.32.** An alert open when Home Assistant restarts is gone, and its top-ups with it (0.2.31's own install did
  that to the day it was built for): each night, before the regroup, `mark_refills` replays the book and marks every
  episode's top-ups as they would have been live (251 on the house, 32 gal since 11-15). Marked top-ups no longer go
  unfiled: they make one candidate of their own, **Top-ups**, never a faucet's, so an ice maker the alert caught can
  still be kept as Small use, which quiets it (a kept appliance, small use or other made mostly of top-ups may hold
  them). Its review is never sure: a toilet's top-ups kept as Small use would quiet the alert too.
- **0.2.33.** The night's marking moved a day's 150 top-ups into Top-ups, and Health read it as a restless regroup (25%
  of the last days' uses moved). A leak's top-ups no longer count toward the unstable check (`checks.moved_share`),
  which the nightly run and `tools/check_book.py` now share.
- **0.2.34.** One evening on the house (2026-12-02): a daughter's 24-minute shower, a toilet's new flapper refilling,
  a sink. The Droplet dropped off its Wi-Fi for 55 s, which ended the shower as lost; then a restart threw away what
  had come since, and the humidity check the shower was waiting for. Its pieces went to two faucets.
  - **A dropout is a gap** (`Splitter.feed`): an unavailable reading no longer ends the run; within LOST_S it carries
    on as it was.
  - **A restart catches up** (`core._catch_up`): a use still running at the stop isn't ended there; at the start the
    meter and the hint sensors are read back from the recorder from the last run taken (`caught_to`), live readings
    held meanwhile, and the uses whose later word was due (`later_due`) get it. The zero a meter reports as it comes
    back, water flowing again within BLIP_S, is dropped.
  - **Humidity files a shower** (`Book._humid_shower`, `settle_humid`): a use as long as a shower whose humidity rose in
    one room only is that room's kept shower or bath within HUMID_JOIN (5 spreads), not only JOIN, and it moves there
    when the humidity comes in. Across three weeks of the house's book this moved 5 uses, each to the shower it was: a
    daughter's 14-minute shower from another bathroom's faucet, three Master showers (2.3-2.7 gal/min) from the
    kitchen faucet and from none.
  - Still open: a shower turned up by more than TURN_UP while other water comes and goes is split in layers (that
    evening, 19 of its 33 gal stayed the shower's). The greedy pairing can't tell "turned up" from "another fixture";
    a run explained as a whole, by the fixtures' shapes, is the way to it.

- **0.2.35.** **A run explained as a whole** (`splitter._explain`). The 12-02 evening's shower had been turned up at 70 s
  (0.93 gal/min to 1.43, the meter reading 2.36 first and easing down over a minute) while a toilet's work and a sink
  came and went; paired rise by rise, the turn-up was a second use, a fall of something else closed it, and layers of
  0.56 and 0.76 gal/min went to faucets: the shower kept 19 of its 33 gal. With one meter, "turned up" and "another
  fixture opened" look the same when they happen; only the rest of the run tells them apart. Now every way a run's
  changes could be uses opening, turned up or down and closing is weighed, a beam search keeping the 48 likeliest at
  each change, and the likeliest whole is kept. The meter's ramps are handled as before (`settle`, `_stretches`); a
  rise ramped over half a minute is one rise (past RAMP_JOIN_S, each part within it of the last and no more than half
  the rise so far: a meter's ramp, not a second flush 17 s after the first).
  - **What a way asks to believe** (nats): each use (parsimony); each use's shape against the fixtures the house kept
    (`Book.shape_cost`: half the squared distance from a part plus how much wider the part is than the narrowest --
    a faucet part spread over every flow says little of any one use; capped; with none kept, the median); each turn
    of a use, gentler in its first 45 s (a shower being set: the upstairs one most mornings starts at 4.3 gal/min and is
    down to 1.4 within 35 s) and more the more it changed; a turn's overshoot easing part of the way back, weighed by
    where it settles; a close whose fall misses what it closed (noise, or the uses left open taking it up -- their
    water easing back up as the pressure returns is cheap, turned down at that moment is a turn like any other); two
    closes at once; water no use holds, by the liter. The 0.2.31 rule stays: a close that leaves a quarter of the
    largest use it closed flowing for 20 s with nothing to hold it is a turn-down.
  - **How the costs were set** (`tools/split_replay.py`): the house's 18 days (11-15 to 12-02, 1,392 runs) split both
    ways, each use placed against a copy of the house's book. In 30 runs the hints (bathroom fans and humidity) and the
    levels made plain what happened -- 48 uses, each a start, an end and a flow; 34 to fit the costs on, 14 kept back
    to check them. The costs were searched and chosen where moving any of them by 15% still finds nearly all.
    Today's pairing found 31 of the 48 (19 of 34, 12 of 14); the new one 47 (33, 14) -- its one miss a flush with a
    shower opened under its end that it reads as a flush and a shower. Long low layers under another use: 14 -> 1.
    224 runs split differently; uses 1,975 -> 1,871. By fixture, against the book: the showers +79 gal, a bedroom
    bathroom's faucet -57 (the layers it had been taking), unsorted -23, the toilets +34.
  - **The 12-02 evening**: one 32 gal shower from 18:48:37, the toilet work (a refill and the flushes on top, ending
    together), the sink. As the sink closed the meter read 1.03 where the shower had read 1.43: one of the two turned as
    the other stopped. The meter can't say which; Flowprint takes the shower as stopping and the sink's water easing up
    (as pressure does), so the shower ends 76 s early and the sink keeps 1.3 gal of it.
  - **Sinks, the dispenser and toilets, by the kitchen's own sensors** (11-29 to 12-02: the sink camera zone's 114
    pulses, and the kitchen radar's Kitchen Sink and Fridge spots as the book kept them at 81 and 29 uses' starts).
    Uses starting while someone was at the sink that run past 5 minutes (a sink merged with other water): camera
    4 -> 2, radar 7 -> 3; at the fridge 4 -> 1. The dispenser still isn't told apart: its uses look like the kitchen
    faucet's, a matter for placing, not splitting. Uses landing on a kept toilet over the 18 days: 255 -> 268, 2 of the
    old ones gone (one the same flush starting 12 s later, one 109 s at 3.4 gal/min the old pairing cut at 45 s).
    (The radar's distances weren't recorded; the house's recorder keeps the kitchen's since 12-02.)
  - Still open: a short bump in the middle of a long level (a sink for a minute during a shower, 35% of its flow) can
    be missed by the stretches' binary segmentation, which looks for one cut at a time; a rise that opens two uses at
    once (a faucet and a flush) is read as one.
- **0.2.36.** **A use's own room reaches a little further** (`Book._room_own`). The first night of 0.2.35 on the house
  (12-02, a busy morning before a trip) split cleanly -- the 03:37 showers matched the bathrooms' humidity, every flush
  came out whole -- but a 7-minute trickle at the primary bathroom's sink, someone there the whole time, went to a kid's
  bathroom faucet nobody was in. The primary faucet has 17 tight parts, and its uses fall in their gaps: 2.6-3.6 spreads
  out, past JOIN, while the kid's faucet, 3 wide parts, fits them. The room settled look-alikes only among the fixtures
  a use already fits (0.2.20), so the room's own faucet was never asked. Now, when every look-alike of a kind a use fits
  is named for a room no one was in as it started, the use's room's own fixture of that kind counts as fitting out to
  ROOM_JOIN (4 spreads). A look-alike of a room someone was in keeps the old rule (the room hint may be the other
  person's), and an unnamed group of that kind keeps it too.
  - **Checked against the book** (1,797 uses re-placed, the house's options): 16 move. Of those started with one
    bathroom active, 13 move into it and none out of it; 3 started with several rooms active and can't be told. Over
    all the uses with one bathroom active, the ones placed in another bathroom: 13 of 369 -> 6 of 375 (more of them
    now land on a bathroom's fixture at all). Placing only: the splitter is 0.2.35's.
- **0.2.37.** **The washer's meter takes its water back** (`Book.not_claimable`, `meter_claims(held=)`,
  `Flowprint._claim_meters`). A week on 0.2.36, the self-check's one problem was the meter: Laundry came to 0.74, 0.55
  and 0.71 of what the washer's own meter counted (12-09 to 12-11), after 0.88-1.02 before. Three causes, read against
  each 15-minute reading:
  - Its 6 gal fills (2.5 gal/min, 2.5 minutes) run like a short shower and went to the primary bathroom's shower, with
    no one there or someone at its sink, its air still; a kept shower's use was the meter's only when someone was in
    another room and not its own. Now, in a bathroom whose humidity Flowprint reads, only its air keeps a shower's or a
    bath's use from the meter (a shower raises it; a fill doesn't); a bathroom it doesn't read keeps 0.2.31's rule.
  - Its 3 gal fills ran like a flush and went to the toilet, which the meter could never take. Now a toilet's use is
    the meter's unless someone was in its bathroom (or its air rose), or no room said where anyone was.
  - A use comes to the book only when its run ends, and since 0.2.35 a run often ends after the reading that counted
    it: the meter claimed only as it read, so those were never its. Now it claims again from the readings it kept (an
    hour) as a run ends and as a use's later word comes in, and a use waits for its later word (its air, an
    appliance's power) first. The uses a rise already holds come out of its share before it takes more, so it never takes more than it
    counted. A reading after a moment the meter was unavailable is counted from its last number (it was lost before).
  - **Checked against the book** (12-12, with the meter's history; claimed after a regroup): Laundry 0.71 -> 0.92,
    0.88 -> 0.98, 0.81 -> 0.92 on 12-09 to 12-11; 11-30 and 12-01 unchanged. Of what it takes back that the old rules
    kept from it, 6 fills were in the primary shower (its air still), 2 at its toilet (people in other rooms). The primary shower's shape, rid of the
    fills, is narrower, so some short uses that fit it only through them go elsewhere (to the kitchen faucet, or a
    toilet candidate not kept); no use humidity put in a bathroom moved.
- **0.2.38.** **The last week claimed again, once** (`Flowprint._reclaim`, `CLAIMS_VERSION`). 0.2.37 claims as water
  comes; the days before it kept what the old rules did, and the self-check's meter problems would stay until they aged
  out. At the first start with a newer CLAIMS_VERSION, the last RECLAIM_DAYS (7) of uses are claimed again from the
  recorder's readings of each appliance's own meter, then regrouped and checked. Only the meters' readings are read:
  a CONTEXT_VERSION change would read every hint sensor again for every use, and the recorder keeps about two weeks
  where the book keeps more, so older uses would lose their rooms and air. Against the house's book (12-12): Laundry
  0.95, 0.98, 0.94 of the meter on 12-09 to 12-11; no older use moves into or out of Laundry.
- **0.2.39.** **One use can be a new fixture** (`relabel_use` with `name`, `kind`: `Book.taught`). A lesson catches a
  fixture as its water starts; a tub filled once, with no lesson, had no way in: `relabel_use` moved a use only to a
  fixture that existed. With a name and no fixture, the use becomes a new kept fixture, its shape a taught part.
- **0.2.40.** **A toilet flushed twice is its own** (`Book._double_flush`). Most mornings the guest bathroom's toilet
  (1.3 gal in 29 s a flush) ran 2.6 gal in 50-60 s, someone in the guest bathroom only, and went to a toilet candidate
  no one kept: too long for one of its flushes. A use none of the kept fixtures fits goes to a kept toilet when half
  of it fits that toilet (its own flow, twice as long), and its bathroom is the only one anyone was in as it started.
  Two toilets at once run at twice the flow, so no half fits; one after the other look like one flushed twice, so
  another bathroom with someone in it leaves the use unsure; a washer's fill runs like one too, so not while an
  appliance runs or its meter claimed the use. A double flush is the toilet's but not its shape (`_refit` leaves a
  toilet's uses beyond JOIN out).
  - **Checked against the book** (12-15, 2,521 uses): 8 move. 5 are double flushes, each with one bathroom occupied
    (three guest-bathroom mornings, two in the primary). The toilet candidate, its other 6 uses too scattered to
    crowd, is gone: one of them fits the primary toilet, and a 20 gal/min spike goes to Other. A sink use just after a
    guest double flush follows it to the guest faucet.
- **0.2.41.** **A shower started at the tub spout is no bath** (`BATH_STEADY`, `Book._shower_not_bath`). On one house a
  shower ran at the tub spout (3.3 gal/min) for about two minutes, then at the head's 2.3. Its mean, 2.9-3.1, fit the
  kept bath (taught from a fill at 3.4) better than the shower, so two showers counted as baths no one took. A tub
  filling runs at the spout's one rate (the house's fills peaked at 1.01 times their mean): a use whose peak ran past
  1.1 times its mean, that its room's kept shower fits too, is the shower's, in the fit and in the humidity rule. A tub
  used on and off is unsteady too: a dog washed in the guest tub (a minute at 5.2 gal/min, four at 1.4) fits no shower
  and stays the bath (the rule's first draft, which dropped every unsteady bath, sent it to the guest faucet).
  - **Checked against the book** (12-20, 3,051 uses, the three corrected uses pinned): none moves. Unpinned, the rule
    puts the two showers in the shower and the dog bath in the bath.
- **0.2.42.** **Two showers at once are told apart by their shape** (`Book._room_kept`). On one house two showers ran at
  once. The second, 0.6 from its own shower's shape (1.4 gal/min for 15 minutes), also fit a slow shape of the other
  bathroom's, and went there: its one room, where someone was seen last, was the other bathroom. When a use as long as
  a shower saw several rooms' humidity rise, those rooms' showers and baths now all stay in the running, and the shape
  and the other hints settle it. With one room's humidity, that room still decides.
  - **Checked against the book** (12-24, 3,328 uses): 1 moves, that shower. The 30 others that ran with two rooms
    humid stay.

## Testing

- `tools/check_book.py local/<house>`: the self-check on a house's own book, regrouped with today's code.

- The engine's tests use made-up traces built by `tests/traces.py`: a flush, a shower, a faucet, overlaps, the meter's
  settling ramp. No real household's readings are committed.
- `tests_ha/` runs the integration in Home Assistant's test harness (`pip install pytest-homeassistant-custom-component`,
  then `python -m pytest -c tests_ha/pytest.ini tests_ha`).
- `tools/split_replay.py local/split-replay` splits a house's flow history with the splitter at a git ref and the
  working tree's, places both against a copy of its book, and prints each day's uses, each fixture's water, the runs
  they split differently and how many of the uses a person could tell (`truth.json`) each finds. House data stays in
  `local/`.
- `tools/replay.py` runs the engine over a Home Assistant history export (the REST API's
  `/api/history/period/...?minimal_response&no_attributes` or the recorder) and prints what it found. Real exports stay
  in `local/`, which git ignores.
