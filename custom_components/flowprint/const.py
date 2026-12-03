"""Flowprint's names, settings and defaults."""

from __future__ import annotations

DOMAIN = "flowprint"

CONF_FLOW_SENSOR = "flow_sensor"
CONF_ROOMS = "rooms"  # entity ids; each one's room is its area
CONF_APPLIANCES = "appliances"  # [{entity_id, name, on_above, within_s}]
CONF_AWAY_ENTITY = "away_entity"
CONF_QUIET_FROM = "quiet_from"
CONF_QUIET_TO = "quiet_to"
CONF_VALVE = "valve"
CONF_CLOSE_VALVE = "close_valve"
CONF_CONTINUOUS_MINUTES = "continuous_minutes"
CONF_HISTORY_DAYS = "history_days"
CONF_WATER_HEATER = "water_heater"  # a tank's temperature sensor, for hot water
CONF_SPOTS = "spots"  # [{spot, fixture, within, sensors: [entity ids]}]: where one fixture is, and who's there
CONF_INVENTORY = "inventory"  # what each room has: {room: {toilet, shower, bath, faucet, appliance: count}}

DEFAULT_QUIET_FROM = 0
DEFAULT_QUIET_TO = 5
DEFAULT_CONTINUOUS_MINUTES = 60
DEFAULT_HISTORY_DAYS = 14
DEFAULT_POWER_ON_ABOVE = 15.0  # W
POWER_WITHIN_S = 600.0
POWER_SCAN_MIN_USES = 100  # the power scan needs this many uses to say anything
POWER_SCAN_DAYS = 14

KEEP_DAYS = 60
STORE_VERSION = 1
SAVE_DELAY_S = 120
TICK_S = 30
# (0.2.34) After a restart, the water Flowprint didn't see -- a use running when Home Assistant stopped, and the meter's
# readings until it listened again -- is read back from the recorder, as far back as this (s).
CATCH_UP_S = 86400
# A zero a meter reports as it comes back (Home Assistant starting, before its first reading), water flowing before it
# and again within this (s), is no stop
BLIP_S = 15
TIMELINE_KEEP_S = 3600

# Areas whose names say they have water, for the rooms first suggested at setup.
WET_AREA_WORDS = ("bath", "toilet", "powder", "restroom", "lavatory", "shower", "kitchen", "laundry", "utility",
                  "mud room", "mudroom", "wet bar")
# Whole words in an entity's id or name that say it's a machine that uses water.
APPLIANCE_WORDS = frozenset({"wash", "washer", "washing", "dishwasher", "dish", "laundry", "ice", "icemaker", "fridge",
                             "refrigerator", "sprinkler", "sprinklers", "irrigation", "softener", "humidifier", "pool"})
# Whole words that say a sensor in a room isn't a person's comings and goings there: a camera's, a radar's or a
# watch's view, an indicator light, or a machine's own part (a washer's drum light). "Laundry" names a room as often as
# a machine, so it doesn't count here.
# Machines that draw no water, whatever their power does with the house's uses: never an appliance hint, never a fixture
# (a dehumidifier takes water out of the air; on one house, its power ran with a third of the uses by chance)
DRY_MACHINE_WORDS = frozenset({"dehumidifier", "dehumidifiers", "dehumidify", "dehumidification"})
NOT_ROOM_WORDS = frozenset({"camera", "radar", "watch", "led", "doorbell", "indicator"} | (APPLIANCE_WORDS - {"laundry"}))

LEAK_KINDS = ("continuous", "low_flow", "too_long", "refills", "unusual")

EVENT_USE = "flowprint_use"
EVENT_LEAK = "flowprint_leak"
EVENT_TAUGHT = "flowprint_taught"  # a fixture was taught: what it learned

# TEACHING: how long to wait for the water to start (min), and how long an appliance's teaching may last at most
TEACH_WAIT_MIN = 2
# A lesson's water has started when the flow rises this much (L/min, about 0.1 gal/min) above the lowest the meter read
# since the lesson began: the meter may still be easing off from someone else's water when a person turns theirs on.
TEACH_RISE_LPM = 0.4
# The use a lesson learns starts no earlier than this before the rise was seen (s): the meter reports every few seconds.
TEACH_START_SLACK_S = 20.0
# A lesson's water has stopped when the flow has settled back, for TEACH_FALL_HOLD_S without falling further, to within
# TEACH_FALL_SHARE of its rise (or TEACH_FALL_LPM, if more) above where the meter stood before it: the meter may never
# read 0 after it (a slow fade, an ice maker), and the lesson would never end. A flow still falling is the meter's own
# fade to 0, which ends the use the usual way.
TEACH_FALL_LPM = 0.2
TEACH_FALL_SHARE = 0.2
TEACH_FALL_HOLD_S = 12.0
TEACH_FALL_STILL_LPM = 0.05
TEACH_APPLIANCE_MAX_MIN = 240

SIGNAL_UPDATE = "flowprint_update"  # the uses, fixtures or alerts changed
SIGNAL_FIXTURES = "flowprint_fixtures"  # the kept fixtures changed (entities to add or remove)
SIGNAL_LIVE = "flowprint_live"  # water started, changed or stopped: what is running now (only Running now listens)

# RUNNING NOW: a use can still be labeled this long after it ended (s)
LABEL_AFTER_S = 300

# A candidate is worth reviewing when it holds this share of the water, or has this many uses.
REVIEW_SHARE = 0.01
REVIEW_USES = 20
REVIEW_PER_VISIT = 12
