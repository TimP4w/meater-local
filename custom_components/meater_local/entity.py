"""Base entity for MEATER Local probes."""
from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity, EntityDescription

from .const import DOMAIN, SIGNAL_PROBE_UPDATE
from .hub import MeaterHub, ProbeState
from .protocol import product_name


class MeaterProbeEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: MeaterHub, probe: ProbeState, description: EntityDescription) -> None:
        self.hub = hub
        self.probe = probe
        self.entity_description = description
        self._attr_unique_id = f"{probe.id_hex}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, probe.id_hex)},
            manufacturer="Apption Labs",
            model=product_name(probe.product_code),
            name=f"{product_name(probe.product_code)} {probe.id_hex[-4:]}",
            serial_number=probe.id_hex,
            sw_version=probe.firmware,
        )

    @property
    def available(self) -> bool:
        return self.probe.fresh

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PROBE_UPDATE.format(self.probe.probe_id),
                self._handle_update,
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()
