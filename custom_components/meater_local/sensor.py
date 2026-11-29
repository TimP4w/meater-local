"""Sensors for MEATER Local."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MeaterConfigEntry
from .const import SIGNAL_LINK_PROBE, SIGNAL_NEW_PROBE, SOURCE_BLUETOOTH, SOURCE_LINK
from .entity import MeaterProbeEntity
from .hub import MeaterHub, ProbeState
from .protocol import COOK_STATES, REPEATER_PROBE_STATES


@dataclass(frozen=True, kw_only=True)
class MeaterSensorDescription(SensorEntityDescription):
    value_fn: Callable[[ProbeState], Any]
    exists_fn: Callable[[ProbeState], bool] = lambda _p: True
    # Only MEATER Link carries cook data; over Bluetooth these would stay empty forever.
    link_only: bool = False
    # Temperatures go stale when the probe stops measuring; booster data does not.
    available_fn: Callable[[ProbeState], bool] = lambda p: p.fresh


def _temp(
    key: str, fn, *, state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT, **kw
) -> MeaterSensorDescription:
    return MeaterSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=state_class,
        suggested_display_precision=1,
        value_fn=fn,
        **kw,
    )


def _sensor_n(i: int) -> MeaterSensorDescription:
    return _temp(
        f"sensor_{i + 1}",
        lambda p, i=i: p.sensors[i] if len(p.sensors) > i else None,
        exists_fn=lambda p: p.product_code is not None and p.product_code >= 16,
    )


def _duration(key: str, fn, **kw) -> MeaterSensorDescription:
    return MeaterSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=fn,
        **kw,
    )


DESCRIPTIONS: tuple[MeaterSensorDescription, ...] = (
    _temp("internal_temperature", lambda p: p.internal),
    _temp("ambient_temperature", lambda p: p.ambient),
    _temp("peak_temperature", lambda p: p.peak, link_only=True),
    _temp("target_temperature", lambda p: p.target, state_class=None, link_only=True),
    *(_sensor_n(i) for i in range(5)),
    _duration("remaining_time", lambda p: p.remaining, link_only=True),
    _duration("total_remaining_time", lambda p: p.total_remaining, link_only=True),
    _duration("elapsed_time", lambda p: p.elapsed, link_only=True),
    MeaterSensorDescription(
        key="cook_state",
        translation_key="cook_state",
        device_class=SensorDeviceClass.ENUM,
        options=COOK_STATES,
        value_fn=lambda p: p.cook_state,
        link_only=True,
    ),
    MeaterSensorDescription(
        key="cook_name",
        translation_key="cook_name",
        value_fn=lambda p: p.cook_name,
        link_only=True,
    ),
    MeaterSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda p: p.battery,
    ),
    MeaterSensorDescription(
        key="booster_battery",
        translation_key="booster_battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda p: p.repeater_battery,
        available_fn=lambda p: p.seen_recently,
    ),
    MeaterSensorDescription(
        key="booster_probe_state",
        translation_key="booster_probe_state",
        device_class=SensorDeviceClass.ENUM,
        options=list(REPEATER_PROBE_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda p: p.repeater_probe_state
        if p.repeater_probe_state in REPEATER_PROBE_STATES.values()
        else None,
        available_fn=lambda p: p.seen_recently,
    ),
    MeaterSensorDescription(
        key="connection",
        translation_key="connection",
        device_class=SensorDeviceClass.ENUM,
        options=[SOURCE_LINK, SOURCE_BLUETOOTH],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda p: p.source,
        # stays available so you can see that the probe went away
        available_fn=lambda _p: True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: MeaterConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = entry.runtime_data

    added: set[tuple[int, str]] = set()

    @callback
    def add_probe(probe: ProbeState) -> None:
        new = [
            d for d in DESCRIPTIONS
            if (probe.probe_id, d.key) not in added
            and d.exists_fn(probe)
            and (probe.has_link_data or not d.link_only)
        ]
        added.update((probe.probe_id, d.key) for d in new)
        async_add_entities(MeaterSensor(hub, probe, d) for d in new)

    for probe in list(hub.probes.values()):
        add_probe(probe)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_NEW_PROBE, add_probe))
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_LINK_PROBE, add_probe))


class MeaterSensor(MeaterProbeEntity, SensorEntity):
    entity_description: MeaterSensorDescription

    def __init__(self, hub: MeaterHub, probe: ProbeState, description: MeaterSensorDescription) -> None:
        super().__init__(hub, probe, description)

    @property
    def available(self) -> bool:
        return self.entity_description.available_fn(self.probe)

    @property
    def native_value(self) -> Any:
        if self.entity_description.key == "connection" and not self.probe.fresh:
            return None
        return self.entity_description.value_fn(self.probe)
