"""Binary sensors for MEATER Local."""
from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MeaterConfigEntry
from .const import SIGNAL_NEW_PROBE
from .entity import MeaterProbeEntity
from .hub import ProbeState
from .protocol import REPEATER_CODES

DOCKED = BinarySensorEntityDescription(
    key="docked",
    translation_key="docked",
    device_class=BinarySensorDeviceClass.PLUG,
)


def _has_booster(probe: ProbeState) -> bool:
    return probe.parent_code in REPEATER_CODES


async def async_setup_entry(
    hass: HomeAssistant, entry: MeaterConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = entry.runtime_data

    @callback
    def add_probe(probe: ProbeState) -> None:
        if _has_booster(probe):
            async_add_entities([MeaterDockedSensor(hub, probe, DOCKED)])

    for probe in list(hub.probes.values()):
        add_probe(probe)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_NEW_PROBE, add_probe))


class MeaterDockedSensor(MeaterProbeEntity, BinarySensorEntity):
    """Probe sits in its booster (MEATER+ / 2 Plus / Pro), from the booster's probe state.

    A booster stops advertising some time after the probe is docked, so the last
    reported state is kept instead of going unavailable.
    """

    @property
    def available(self) -> bool:
        return self.probe.repeater_probe_state is not None

    @property
    def is_on(self) -> bool | None:
        return self.probe.repeater_probe_state == "in_charger"
