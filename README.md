# Flowprint

**Which fixture used the water, and is anything leaking: from one flow meter, in Home Assistant, all local.**

Every fixture leaves a flow fingerprint. A toilet refills at about 3 gal/min for half a minute. A shower runs at about
2 gal/min for minutes. A faucet runs below that, briefly. A washing machine fills the same amount again and again. An
ice maker sips on a schedule. Flowprint watches a whole-house flow-rate sensor, splits the flow into separate uses
(including ones that overlap), groups the uses that look alike into fixtures you name, and watches for leaks.

> **Status: building.** Nothing to install yet. The engine splits flow into uses, groups them into fixtures, tells
> look-alikes apart with room and appliance sensors, and watches for leaks (see [the plan](docs/PLAN.md)); the Home
> Assistant side comes next.

## What it will do

### Uses
- Splits the flow into separate uses at the sharp steps where valves open and close, so a toilet flushing while a faucet
  runs counts as two uses, not one.
- Ignores the meter's own smoothing (the slow ramp down a meter draws after the water stops).
- Records each use with its flow, duration, volume and time.

### Fixtures
- Groups uses that look alike into candidate fixtures ("about 3.5 gal/min, 28 s, 1.6 gal, 41 uses").
- You confirm, name, merge or split them, or mark one as not a fixture. One wrong use can be relabeled on its own.
- Optional hint sensors make it sharper: an appliance's running state, a room's motion or lights. That is how it tells
  two fixtures that look the same apart, like two identical toilets.
- Learns from what you correct.

### Leaks
- **Continuous flow**: the water hasn't stopped for an hour (a running toilet, a hose left on, a burst pipe).
- **Trickle**: a small flow that never stops (a dripping faucet, a slab leak).
- **Repeated refills**: the same small refill again and again with no one around (a toilet flapper).
- **Too long**: water runs far longer than anything in the house runs at that flow (a stuck fill valve, a hose).
- **Unusual**: a large use at night or while everyone is away, with no appliance running.
- Optionally closes a shut-off valve when a leak is certain.

### In Home Assistant
- For each fixture you keep: uses and gallons today, last used, and running now.
- An event for every use, for automations.
- Binary sensors for each kind of leak.
- Services to rename, confirm, merge, split and relabel, so any frontend can offer the review.

## What it needs

A Home Assistant sensor for whole-house flow rate that updates every few seconds while water runs. Flowprint is built
and tested on a [Hydrific Droplet](https://www.home-assistant.io/integrations/droplet/) (a reading about every 4
seconds), and any fast flow sensor should work. A meter that reports once a minute is enough for leaks, but too slow to
tell fixtures apart.

## With Mantel

[Mantel](https://github.com/jazzphone/mantel) shows Flowprint's fixtures on its Water page and offers the review in its
Settings: what Flowprint found, a small picture of each fixture's flow, and recent times to jog your memory. Every
change goes back to Flowprint through its services, so Home Assistant stays the one place that holds the data.
Flowprint works without Mantel.

## Credits

- [Water Monitor](https://github.com/markaggar/Water-Monitor) (MIT) pioneered water sessions and leak detection from a
  Droplet in Home Assistant; Flowprint's leak checks build on its ideas.
- The fixture approach follows published research on telling fixtures apart from a single sensor, among them
  [HydroSense](https://homes.cs.washington.edu/~jfogarty/publications/pmc2012.pdf) and
  [this survey](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4883429/).

## License

MIT. See [LICENSE](LICENSE).
