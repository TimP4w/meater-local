"""Constants for MEATER Local."""
from datetime import timedelta

DOMAIN = "meater_local"

SIGNAL_NEW_PROBE = f"{DOMAIN}_new_probe"
SIGNAL_PROBE_UPDATE = f"{DOMAIN}_probe_update_{{}}"
SIGNAL_BLE_STATE = f"{DOMAIN}_ble_state"
# Fired once per probe, the first time MEATER Link data arrives for it.
SIGNAL_LINK_PROBE = f"{DOMAIN}_link_probe"

SOURCE_LINK = "meater_link"
SOURCE_BLUETOOTH = "bluetooth"

SUBSCRIBE_INTERVAL = timedelta(seconds=5)
AVAILABILITY_INTERVAL = timedelta(seconds=15)
# Data older than this marks entities unavailable.
STALE_AFTER = 90.0
# In Bluetooth fallback mode, don't grab the probe if MEATER Link data is fresher than this.
LINK_FRESH_FOR = 30.0
