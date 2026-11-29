"""Constants for the Salda Smarty integration."""

DOMAIN = "salda_smarty"

CONF_UNIT_ID = "unit_id"

DEFAULT_NAME = "Salda Smarty"
DEFAULT_PORT = 502
DEFAULT_UNIT_ID = 1

# The MB-Gateway answers one request at a time and drops requests that overlap with
# another client's, so poll gently (the panel's 3 s polling knocked other clients off).
DEFAULT_SCAN_INTERVAL = 15
MIN_SCAN_INTERVAL = 5
MAX_SCAN_INTERVAL = 300

# The weekly schedule, holidays, fan power, sensor corrections, the manual bypass position and
# the alarm log change rarely: read them (5 more requests) about this often, and right after a
# settings write.
SETTINGS_INTERVAL = 300

# About 1 in 10 requests times out. Keep the last values through a couple of missed
# polls instead of flashing every entity "unavailable".
FAILED_POLLS_BEFORE_UNAVAILABLE = 3
