"""Bluetooth on/off switch for MEATER Local.

Turn it off to release the probe so the phone app can connect to it again.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MeaterConfigEntry
from .const import DOMAIN, SIGNAL_BLE_STATE
from .hub import MeaterHub


async def async_setup_entry(
    hass: HomeAssistant, entry: MeaterConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([MeaterBluetoothSwitch(entry.runtime_data)])


class MeaterBluetoothSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "bluetooth"
    _attr_icon = "mdi:bluetooth"

    def __init__(self, hub: MeaterHub) -> None:
        self.hub = hub
        self._attr_unique_id = f"{hub.entry.entry_id}_bluetooth"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, hub.entry.entry_id)},
            name="MEATER Local",
            manufacturer="Apption Labs",
            model="MEATER Link / Bluetooth bridge",
        )

    @property
    def is_on(self) -> bool:
        return self.hub.ble_enabled

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"connected_devices": self.hub.ble_connected}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.hub.async_set_ble_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.hub.async_set_ble_enabled(False)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_BLE_STATE, self._update)
        )

    @callback
    def _update(self) -> None:
        self.async_write_ha_state()
