<p align="center"><img src="custom_components/flowprint/brand/icon@2x.png" width="128" alt="Flowprint"></p>

# Flowprint

**Which fixture used the water, and is anything leaking: from one flow meter, in Home Assistant, all local.**

Every fixture leaves a flow fingerprint. A toilet refills at about 3 gallons a minute for half a minute. A shower runs
at about 2 gallons a minute for minutes. A faucet runs below that, briefly. A washer fills the same amount again and
again. Flowprint watches your whole-house flow sensor, splits the flow into separate uses (even ones that overlap,
like a flush while a faucet runs), groups the uses that look alike into fixtures you name, and watches for leaks.

It runs inside Home Assistant on your own hardware. Nothing goes to the cloud.

> **Version 0.2.** Flowprint is new. It was built and tested on one house with a Hydrific Droplet. If something
> looks wrong in yours, please [open an issue](https://github.com/jazzphone/flowprint/issues).

## What you get

- **A device for each fixture you keep** ("Hall Toilet", "Primary Shower", "Kitchen Faucet"), each with:
  - **Uses today** and **Water today**
  - **Last used**
- **Leak sensors** that turn on when:
  - **Continuous flow**: the water hasn't stopped for an hour (a running toilet, a hose left on, a burst pipe).
  - **Trickle**: a small flow never stops (a dripping faucet, a slab leak).
  - **Running too long**: water runs far longer than anything in your house runs at that flow (a stuck fill valve).
  - **Repeated refills**: the same small draw comes again and again at even gaps, a toilet leaking into its bowl and
    topping its tank up. The alert names the toilet that flushed just before they began, and once they stop, the one
    whose flush stopped them (flushing reseats a flapper): the one whose flapper isn't sealing. Alike by how much water
    each drew, so it counts a top-up the meter showed as a quick burst and one it smeared into a slow trickle the
    same, and one it cut in two as one. Top-ups go to a candidate of their own, **Top-ups**, never a faucet, so a
    faucet that runs like them doesn't learn their shape.
  - **Unusual use**: a big use happens in the quiet hours or while you're away, with no appliance running.
- **Other**, a device for everything not in a fixture you kept (candidates, unsorted uses, ones you said aren't
  fixtures), so your fixtures and Other always add up to all your water.
- **Last use** and **Water today** sensors for the whole house, and a **Fixtures to review** count.
- An event for every use (`flowprint_use`) and every leak alert (`flowprint_leak`), for your automations.
- Everything a dashboard needs on the sensors themselves: the house's **Water today** carries today by the hour and by
  fixture, and each fixture's carries its room, kind, week, usual use and recent uses (liters; not recorded).
- Optionally, it **closes your shut-off valve** when a leak is certain.

## What you need

- **Home Assistant 2025.6 or newer**, with [HACS](https://hacs.xyz).
- **A whole-house flow sensor that updates every few seconds while water runs.** It must report the flow *right
  now* (gal/min or L/min), not a running total. A [Hydrific Droplet](https://www.home-assistant.io/integrations/droplet/)
  does (about every 4 seconds). A meter that reports once a minute is enough for some leak alerts, but too slow to
  tell fixtures apart.
- **Optional but worth it.** The more of these you have, the surer Flowprint's recommendations are:
  - **Motion or occupancy sensors, lights and bathroom exhaust fans in your bathrooms, kitchen and laundry room**, each
    in its area. They tell Flowprint which room was busy when water ran. That's how it tells two toilets that look the
    same apart, and how it names fixtures by their room. An exhaust fan is the strongest sign of a shower.
  - **A tank water heater that reports its temperature** (its lower tank, if it reports two). Hot water drawn drops it,
    so Flowprint can tell hot uses from cold: a shower is always hot, a toilet always cold.
  - **A sensor that says your washer or dishwasher is running**: a "running" sensor, or a power sensor on its
    circuit or plug. It lets Flowprint recognize the machine's fills, and keeps them from looking like a leak at
    night. Flowprint scans your power sensors for you (see below).

## Install

1. **Add Flowprint to HACS.** Click this button and confirm. It opens HACS in your Home Assistant with Flowprint
   filled in:

   [![Open your Home Assistant instance and open Flowprint in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jazzphone&repository=flowprint&category=integration)

   No button? In HACS, open the **⋮** menu (top right), choose **Custom repositories**, paste
   `https://github.com/jazzphone/flowprint`, choose **Integration** as the type, and press **Add**.
2. **Download it.** On Flowprint's page in HACS, press **Download**.
3. **Restart Home Assistant** (Settings → System → the power icon → Restart).
4. **Add the integration.** Click this button, or go to Settings → Devices & services → **Add integration** and search
   for Flowprint:

   [![Open your Home Assistant instance and start setting up Flowprint.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=flowprint)

## Set up

Setup is a few short screens. Only the first one is required.

1. **Your water meter.** Pick the sensor that reports how fast water is flowing now. For a Droplet it's the one named
   like `sensor.droplet_..._flow_rate`.
2. **Where water gets used.** Flowprint picks the motion and occupancy sensors, lights and exhaust fans it finds in
   areas with names like *bathroom*, *kitchen* and *laundry* (not cameras, radar or a machine's own lights). Add or
   remove any. Each sensor's room is its **area**, so if your sensors aren't in areas yet, put them in areas first
   (Settings → Areas). Flowprint picks door sensors only if you add them. It also picks the **humidity sensors of
   bathrooms**: a shower's humidity rises in its bathroom and nowhere else, which tells two showers apart better than
   any motion sensor. Once a long use's humidity has risen in one bathroom only, it goes to that bathroom's shower or
   bath, even run longer or lower than usual.
3. **What's in each room.** One screen for each room your sensors are in: how many toilets, showers, baths, sinks
   and water appliances it has. Flowprint fills in a guess from the room's name; put it right. It's the surest thing
   Flowprint knows: it never credits, names or splits a toilet, a shower or a bath into a room that has none (a
   bathroom that's only a sink, a laundry room with no sink), and *Fixtures to review* lists what you said a room has
   that it hasn't found yet (`not_found`), one to **Teach**: Configure's review shows them, and **Configure → Teach a
   fixture** lists them first ("Guest Bathroom sink (not found yet)"): pick one, run it, and it's a kept fixture.
   **Other water fixtures** names anything else there that uses water, with commas between (Fridge Dispenser, Ice
   Maker, Pot Filler): each is not found yet until a kept fixture has its name ("Kitchen Fridge Dispenser").
4. **Machines and hot water.** Pick sensors that say a washer, dishwasher or other machine is running, and your water
   heater's tank temperature if it reports one. For a power sensor, Flowprint shows what it reads right now and asks
   above how many watts the machine is running. Pick a little above what it draws when it's off (a washer that idles
   at 3 W and works at 300 W: try 15 or 20). **A machine that counts its own water** (a washer with a *water
   consumption* sensor) needs nothing more: Flowprint finds that meter on the machine's device, and each time it reads
   higher, the uses just before it, up to what it counted, are that machine's, whatever their shape. Not sure which
   circuit is which? Skip it for now: after a few days,
   **Configure → Rooms and appliances** scans every power sensor against your water and lists the ones that run with
   a fixture, with the watts already filled in.
5. **Spots** (optional, Configure → Spots). A spot is a place in a room where one fixture is, like the kitchen sink,
   with the sensors that say someone is there: a camera's zone, or a presence radar's moving and still distance
   ("someone is there from" and "up to" so many inches; a reading of 0 is no one). One radar can say two spots by
   their ranges: the sink 40-100 in from it, the fridge 120-160. A radar's distance counts only while its own
   target sensor (on the same device, "moving target" for "moving distance") says someone is there: a radar keeps its
   last distance after they've gone. Water that runs while someone is at the
   spot counts toward its fixture. When a radar saw no one within its distance for the whole use, the water isn't the
   spot's fixture's if it fits another one, which is how a fridge's dispenser that runs like the kitchen faucet gets
   its own uses. A camera can only say someone was there: its silence says nothing.
6. **Leak alerts.**
   - **Quiet hours** are when nobody should be using much water (midnight to 5 a.m. to start).
   - **Away when** is optional: a zone (away when no one is in it, like `zone.home`), an alarm panel (away when
     armed away or vacation), or a toggle (away when on).
   - **Water that never stops, after**: how long water may run without stopping before Continuous flow turns on (an
     hour to start). Twice that long, the leak is *certain*.
   - **Shut-off valve** and **Close the valve when a leak is certain** are optional. Leave the closing off until
     you've watched the alerts for a while.
   - **Learn from the past**: how many days of your recorder's history Flowprint reads now (14 to start). With
     history, fixtures show up today instead of in a week.

You can change everything later: Settings → Devices & services → Flowprint → **Configure**.

## The first days: review your fixtures

Flowprint finds candidate fixtures on its own and recommends what each one is, with a name, a confidence and its
reasons. You accept or correct them. Until you do, they don't become devices.

1. Go to Settings → Devices & services → Flowprint → **Configure** → **Review fixtures**.
2. First, Flowprint lists the recommendations it's **sure** about, like:

   > - Toilet 1: Split it into Hall Bath Toilet, Primary Bath Toilet and Guest Bath Toilet
   > - Shower 1: Keep it as Primary Bath Shower
   > - Faucet 1: Keep it as Kitchen Faucet
   > - Faucet 3: It's Laundry

   Accept them all with one click, or go through every one yourself.
3. Then the rest, one at a time, biggest first:

   > About 4.6 uses a day, typically 1.6 gal/min for 14 s, 0.43 gal each: 2% of your water.
   > **Recommended: It's Laundry** (medium confidence), because 93% of its uses start while Laundry runs; cold water
   > only.

   Choose **Accept the recommendation**, **Keep it** under your own name and kind, **Not a fixture**, or **Skip it**.

A recommendation is one of four things:
- **Keep it** as a fixture named for its room and kind ("Kitchen Faucet").
- **Split it by room**: two toilets that work the same can't be told apart by their water, so Flowprint splits them
  by which bathroom was busy, and names each for its room.
- **Add it to** a fixture you already kept: the same faucet used two ways (a quick rinse, a sink full) shows up as two
  candidates.
- **It's** an appliance whose running sensor follows it ("Laundry").

**Fixtures you've kept are checked again** as Flowprint learns more: Configure → **Check kept fixtures**. It may
recommend removing one with no uses left, adding one to an appliance once a circuit shows it's the washer's, renaming
one still named for its shape ("Faucet 2") for its room, or moving another room's uses out of a fixture (kitchen uses
that landed in a bathroom faucet that runs the same way). Hands washed right after a flush count for that toilet's
bathroom, surer than any motion sensor, so a bathroom whose toilet you kept can get its own faucet from them. It never merges a fixture you named for a room into another
room's. To remove one you kept by mistake, open its device (Settings → Devices & services → Flowprint) and choose **Delete** in its ⋮ menu, or call `flowprint.remove_fixture`; renaming the device renames the fixture.

Its confidence adds up the evidence: how many uses it has, how clearly one room (or its exhaust fan) goes with it, how
strongly an appliance follows it, and whether its hot water fits (a shower is hot, a toilet cold).

The **Fixtures to review** sensor tells you when there's something new to look at. Flowprint regroups every night at
3:30, so give it a few days. Fixtures that run rarely (a bath, a hose) need a few uses before they show up.

**Good to know:**
- **Ice makers, water softeners and fridge dispensers** refill on their own, which looks like a leaking toilet. When
  one shows up (if Repeated refills caught it first, as **Top-ups**), keep it and choose the kind *Small use* or
  *Appliance*. Flowprint then stops counting it toward Repeated refills. If it's a toilet, fix the toilet and leave
  Top-ups be.
- **Restarts and dropouts.** A use running when Home Assistant restarts isn't lost: Flowprint reads the meter back
  from the recorder when it starts and ends the use whole. When the meter drops off its Wi-Fi for a few minutes, the
  use running carries on across the gap. Water that ran while Home Assistant was down isn't recorded, so it can't be
  sorted.
- **Two sinks in one bathroom** that run the same usually stay one fixture ("Primary Bath Faucet"). Flowprint can only
  split them if they run differently or have a sensor each.
- **Appliance fills** are found when a machine's running sensor says so. Flowprint's review says "most of its uses
  start while the Washer runs" and suggests naming it after the machine.

## Leak alerts

Each alert is a binary sensor on the Flowprint device. Its **details** attribute says what happened: for example,
"Water has run without stopping for 75 min". Flowprint turns alerts off on their own when the water stops; Repeated
refills and Unusual use stay on for 12 hours. The **Clear leak alerts** button turns them all off now.

To get a phone notification, add an automation like this (Settings → Automations → Create → ⋮ → Edit in YAML), with
your own notify service:

```yaml
alias: Water leak alert
triggers:
  - trigger: event
    event_type: flowprint_leak
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: Water alert
      message: "{{ trigger.event.data.text }}"
```

## In the Energy dashboard

Your fixtures can show as individual water devices in the Energy dashboard: Settings → Dashboards → Energy → Water
consumption → **Add device**, and pick each fixture's **Water today** sensor (and Other's). They count the same water
as your meter, split by fixture. If you already list an appliance's own water sensor there (a washer that reports its
water), list either it or Flowprint's fixture for it, not both, or that water is counted twice.

## For automations and dashboards

- **`flowprint_use`** fires after every use with `fixture`, `fixture_id`, `kind`, `use_id`, `start`, `duration_s`,
  `flow_lpm`, `volume_l`, `room` and `alternatives` (the other kept fixtures it fits as well, likeliest first, each
  with `fixture_id` and `fixture`: what else it could have been).
- **`flowprint_taught`** fires when a teaching ends, with `fixture_id`, `fixture`, `uses`, `liters`, `seconds`,
  `flow_lpm`, `clean`, `like` (a kept fixture of its room it runs like, if any) and `adopted` (the unnamed uses that
  came with it).
- **`flowprint_leak`** fires when an alert begins, with `kind`, `text`, `certain`, `fixture_id` and `since`.
- **Actions** (Developer tools → Actions), with fixture ids like `f3` from *Get fixtures*:

| Action | What it does |
|---|---|
| `flowprint.get_fixtures` | Every fixture, kept or not, with its typical use, rooms, recommendation and recent uses |
| `flowprint.accept_recommendation` / `flowprint.accept_sure` | Does what Flowprint recommends, for one or for every sure one |
| `flowprint.rename_fixture` | Names a fixture, which keeps it |
| `flowprint.set_kind` | Says what kind it is |
| `flowprint.keep_fixture` / `flowprint.ignore_fixture` | Keeps it as named, or puts it out of the way |
| `flowprint.merge_fixtures` | Two fixtures are one |
| `flowprint.split_fixture` / `flowprint.split_by_room` | One fixture is really several |
| `flowprint.relabel_use` | Moves one use to another fixture, or to none |
| `flowprint.label_now` | Says which fixture the water running now is (or the use that just ended) |
| `flowprint.teach` / `flowprint.stop_teaching` | Learns the next use (an appliance's fills) as a fixture, or a new one |
| `flowprint.forget_lesson` | The last lesson learned someone else's water: undoes it |
| `flowprint.remove_fixture` | Removes a fixture kept by mistake; its uses count as Other again |
| `flowprint.regroup` | Regroups now instead of tonight |
| `flowprint.clear_leaks` | Turns the leak sensors off |

Flowprint keeps 60 days of uses in Home Assistant's storage.

### Running now, and teaching

**Running now** (`select.flowprint_running_now`) shows what the water running now is: Flowprint's likeliest kept
fixture for it, from its flow so far, how long it has run and the room sensors. Pick another fixture while it runs (or
in the few minutes after it stops) and that use is labeled: Flowprint keeps it there and learns from it. Its
attributes say what else it could be (`guess`), the use that just ended (`use_id`), and any teaching.

**Teach a fixture, walked through** (Configure → Teach a fixture): pick it, and Flowprint shows what its meter reads as
you go: *turn it on now* (the way you usually do, not full open), *keep it running* (a countdown), *turn it off now*,
then what it learned, and **was that you?** If someone else's water ran instead, *forget it* undoes the lesson. The
lesson starts when the meter's reading **rises** after you pick it (even while it's still easing off from water that
ran before), and learns only the water from that rise. **Something else…** teaches a fixture Flowprint has no name
for yet, a fridge's water dispenser: pick its room, name it, say its kind.

**A new fixture beside what Flowprint already found.** When the lesson's water fits a group of uses Flowprint found
but nobody named, mostly in the new fixture's room, that group *is* the fixture: it takes the name and keeps its uses
(one fixture, not two). When it runs like a fixture you already kept in that room, the last screen says so and asks:
*keep it apart* (two fixtures), or *it's the same: make them one*. Two fixtures that run alike in one room can't be
told apart by water: a use that could be either goes to the one used more, until you've said a few were the new one
(on Running now, as they run).

**Teach a fixture** from anywhere else when you want Flowprint to know one for sure: press its **Teach** button (on the fixture's device,
or call `flowprint.teach` with the fixture, or a `name` for a new one), then run it, and only it. A notification says
it's learning, then what it learned; **Forget last lesson** (on the Flowprint device) undoes it. Flowprint waits 2 minutes for the water to start and learns the use
that follows as that fixture: a new one is kept straight away. For an appliance, set `appliance: true`: every fill
in the next 90 minutes (or the minutes you give) is its, until `flowprint.stop_teaching`. `flowprint_taught` fires
when it's done, with what it learned, and `clean: false` if something else ran at the same time (run it again).

### Verify uses: Flowprint asks about the ones it's least sure of

**Configure → Verify uses** shows the recent uses Flowprint is least sure of, one at a time, least sure first: when it
was, how much and how long, which room someone was in, and what Flowprint thinks it was, with what else it could be.
Pick the fixture it was (or *Something else*, *Not a fixture*, or *Not sure: skip it*). Each answer keeps that use
where it belongs and teaches the fixture its shape, its rooms and its times, so the answers that teach the most are
asked for first. `flowprint.get_fixtures` lists the same uses (`to_verify`).

**What Flowprint learns on its own.** Every use is sorted by its shape and by what's known of it: the rooms someone
was in, a spot, its hot water, a fan, humidity, an appliance's own meter, and (0.2.20) its **part of the day**,
**weekday or weekend**, and **how many people were home** (every `person.*`, no setting). Each fixture's uses teach
it how often each of those comes, so a shower at 7 on a weekday and a bath on a Saturday night each lean the right
way. Two fixtures of one kind that run alike, each named for its room, are told apart by the use's room as it comes
in. `flowprint.get_fixtures` gives each fixture's `habits`: its share of uses by part of the day, by weekday or
weekend, and by people home.

### Flowprint checks itself every night

Flowprint learns all day; each night (3:30, after it regroups) it checks what must stay true however it learns, and
the **Health** sensor says *OK* or what needs a look (each finding in its `findings`). A new problem also sends a
notification. `flowprint.self_check` runs it now.

- An appliance that counts its own water (a washer) holds what its meter counted, day by day, and only that.
- No faucet holds a use faster than a faucet can run (US faucets are capped at 2.2 gal/min).
- No appliance holds water from while its own sensor said it was off.
- A toilet, shower or bath is kept only in a room said to have one, and a sink in a room with no toilet holds few
  flush-shaped uses.
- No fixture's shape sprawls; a night's regroup moves few uses; little water is left in no kept fixture.

**And it tunes its own numbers, within those checks.** After the check, it proposes the numbers first set from one
house's measurements again from yours (each appliance's fill: how fast and how long; the refill leak check, only ever
toward catching more, and only if every past episode still alerts), within limits it never leaves,
tries each on a copy of your uses, and keeps it only if no check is worse there. A change followed by a new problem
the next night is put back. The Health sensor lists what it tuned (`tuned`, `tuning_log`); `flowprint.tune` runs it
now. It never changes your own settings.

The same checks are in the tests, and `tools/check_book.py` holds a copy of a house's own book (kept in `local/`,
which git ignores) to them, so a change that breaks one fails before it ships.

### Tell Flowprint when it's wrong

Every use you put right is one Flowprint learns from: the room sensors, hot water and humidity of that use now count
for the right fixture. Two ways:

- **Ask on your phone.** The blueprint *Flowprint - ask which fixture it was* sends a notification after a use that
  could have been another fixture ("Which fixture was that? Flowprint thinks Kitchen Faucet."), with a button for each
  one it could have been. Your tap moves the use. Pick which kinds to ask about, how often at most, and the hours.

  [![Import the blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fjazzphone%2Fflowprint%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fflowprint%2Fask_which_fixture.yaml)

- **From a dashboard.** Each fixture's *Water today* sensor lists its last uses in its `recent` attribute, each with
  its `id`. `flowprint.relabel_use` with that `use_id` and another `fixture_id` moves it (Mantel's fixture sheet does
  this with a tap).

## Troubleshooting

- **"Nothing to review right now."** Flowprint needs some uses first. If you set *Learn from the past* to 0, wait a
  few days, or check that the flow sensor changes while water runs (Developer tools → States).
- **Fixtures show "Rooms: no room sensors said".** The room sensors you picked aren't in areas, or nothing was active
  within 5 minutes before the water ran. Put the sensors in areas, then Configure → Rooms and appliances.
- **Every use looks the same, or uses run together.** The flow sensor probably updates too slowly. Flowprint needs a
  reading every few seconds while water runs.
- **Recommendations are only medium or low.** Give Flowprint more to go on: room sensors or exhaust fans in more
  rooms, bathroom humidity sensors, the water heater's temperature, and the appliances the power scan finds
  (Configure → Rooms and appliances).
- **A sink used right after a shower.** Flowprint credits it to the shower's bathroom when that room shows anyone (or
  no room does), and says no hot or cold for it while the water heater recovers from the shower.
- **Faucets end up in the wrong room.** A motion sensor on a bathroom's ceiling often misses someone standing still
  at the sink. Flowprint goes by the room someone left right after a short use, and by a flush just before it, but a
  sensor that sees the sink (a presence sensor, or a camera zone on it) and your corrections help most.
  When you change them, Flowprint reads their history again, so the recommendations improve right away.
- **A machine's fills keep showing up as Unusual use at night.** Add its running sensor or power sensor under
  Configure → Rooms and appliances.

## With Mantel

[Mantel](https://github.com/jazzphone/mantel), a Home Assistant dashboard, can show Flowprint's fixtures on its Water
page and run the review from its Settings. Flowprint works without it.

## How it works

The engine (`custom_components/flowprint/engine/`) is plain Python with no Home Assistant code. It:

- splits the flow into uses at the moments valves open and close, explaining each stretch of water as a whole (a
  shower turned up is still one shower; a sink opened beside it is another use),
- groups uses into fixtures by flow and duration, with room and appliance hints to tell look-alikes apart,
- and runs the leak checks.

[docs/PLAN.md](docs/PLAN.md) explains each part and what it found on a real house.

## Credits

- [Water Monitor](https://github.com/markaggar/Water-Monitor) (MIT) pioneered water sessions and leak detection from a
  Droplet in Home Assistant; Flowprint's leak checks build on its ideas.
- The fixture approach follows published research on telling fixtures apart from a single sensor, among them
  [HydroSense](https://homes.cs.washington.edu/~jfogarty/publications/pmc2012.pdf) and
  [this survey](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4883429/).

## License

MIT. See [LICENSE](LICENSE).
