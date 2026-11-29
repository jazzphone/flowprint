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

DEFAULT_QUIET_FROM = 0
DEFAULT_QUIET_TO = 5
DEFAULT_CONTINUOUS_MINUTES = 60
DEFAULT_HISTORY_DAYS = 14
DEFAULT_POWER_ON_ABOVE = 15.0  # W
POWER_WITHIN_S = 600.0

KEEP_DAYS = 60
STORE_VERSION = 1
SAVE_DELAY_S = 120
TICK_S = 30
TIMELINE_KEEP_S = 3600

# Areas whose names say they have water, for the rooms first suggested at setup.
WET_AREA_WORDS = ("bath", "toilet", "powder", "restroom", "wc", "lavatory", "shower", "kitchen", "laundry", "utility",
                  "mud room", "mudroom", "pantry", "wet bar", "garage")
APPLIANCE_WORDS = ("wash", "dish", "laundry", "ice", "fridge", "refrigerator", "sprinkler", "irrigation", "softener",
                   "humidifier", "pool")

LEAK_KINDS = ("continuous", "low_flow", "too_long", "refills", "unusual")

EVENT_USE = "flowprint_use"
EVENT_LEAK = "flowprint_leak"

SIGNAL_UPDATE = "flowprint_update"  # the uses, fixtures or alerts changed
SIGNAL_FIXTURES = "flowprint_fixtures"  # the kept fixtures changed (entities to add or remove)

# A candidate is worth reviewing when it holds this share of the water, or has this many uses.
REVIEW_SHARE = 0.01
REVIEW_USES = 20
REVIEW_PER_VISIT = 12
