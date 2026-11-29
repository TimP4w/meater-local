"""MEATER Local: cloud-free MEATER probes via MEATER Link (Wi-Fi) and Bluetooth."""
from __future__ import annotations

import random

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .hub import MeaterHub

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH]

type MeaterConfigEntry = ConfigEntry[MeaterHub]


async def async_setup_entry(hass: HomeAssistant, entry: MeaterConfigEntry) -> bool:
    client_id = entry.data.get("client_id")
    if not client_id:
        client_id = random.getrandbits(63) | 1
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "client_id": client_id}
        )
    hub = MeaterHub(hass, entry, client_id)
    entry.runtime_data = hub
    await hub.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Pick up probes that were already advertising before we started.
    hub.async_scan_existing()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MeaterConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded
