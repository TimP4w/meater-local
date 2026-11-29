"""End-to-end tests for MEATER Local inside a real Home Assistant instance."""
from __future__ import annotations

import asyncio
import struct
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.meater_local import protocol as p
from custom_components.meater_local.const import DOMAIN

PROBE_ID = 0x1122334455667788
BOOSTER_ID = 0x00000000AABBCCDD


# ---------------------------------------------------------------- helpers
def _v(tag, val):
    return p._enc_field_varint(tag, val)


def _zz(v):
    return (v << 1) ^ (v >> 63)


def link_packet(internal_c=40.0, connected=True) -> bytes:
    header = _v(1, p.LINK_ID) + _v(2, 17) + _v(3, 8) + _v(4, 7) + p._enc_field_fixed64(5, 999)
    setup = _v(1, 3) + _v(2, 2) + _v(3, _zz(57 * 32)) + p._enc_field_bytes(9, b"Brisket") + _v(99, 96)
    status = (
        _v(1, _zz(int(internal_c * 32))) + _v(2, _zz(150 * 32)) + _v(3, _zz(41 * 32))
        + _v(4, _zz(1200)) + _v(5, 600) + _v(6, _zz(1500))
        + p._enc_field_bytes(7, b"".join(p._enc_varint(_zz(t * 32)) for t in (60, 55, 50, 45, 40)))
    )
    probe = p._enc_field_fixed64(1, BOOSTER_ID) + p._enc_field_bytes(3, setup) + p._enc_field_bytes(4, status)
    charge = _v(1, 2) + _v(2, 80) + _v(3, 30)
    dev = (
        p._enc_field_bytes(1, probe) + p._enc_field_fixed64(5, PROBE_ID) + _v(6, 16)
        + p._enc_field_bytes(7, charge) + p._enc_field_bytes(8, b"v2.0.1")
        + _v(9, 1 if connected else 0) + _v(10, 0)
    )
    booster = (
        p._enc_field_bytes(2, b"") + p._enc_field_fixed64(5, BOOSTER_ID) + _v(6, 113)
        + p._enc_field_bytes(7, _v(1, 1) + _v(2, 95) + _v(3, 0)) + _v(9, 1) + _v(10, 0)
    )
    master = _v(1, 2) + _v(2, 0) + p._enc_field_bytes(3, dev) + p._enc_field_bytes(3, booster)
    return p._enc_field_bytes(1, header) + p._enc_field_bytes(3, master)


@pytest.fixture
def bt_mocks():
    callbacks = []

    def register(hass, cb, matcher, mode):
        callbacks.append(cb)
        return lambda: None

    with (
        patch("custom_components.meater_local.hub.bluetooth.async_register_callback", side_effect=register),
        patch("custom_components.meater_local.hub.bluetooth.async_discovered_service_info", return_value=[]),
        patch("custom_components.meater_local.hub.MeaterHub._start_link", return_value=None),
    ):
        yield callbacks


async def setup(hass: HomeAssistant, options=None) -> MockConfigEntry:
    hass.config.components.add("bluetooth_adapters")
    hass.config.components.add("bluetooth")
    entry = MockConfigEntry(domain=DOMAIN, data={"client_id": 12345}, options=options or {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def state(hass, suffix):
    matches = [s for s in hass.states.async_all("sensor") if s.entity_id.endswith(suffix)]
    assert matches, f"no sensor ending in {suffix}: {[s.entity_id for s in hass.states.async_all()]}"
    return matches[0]


# ------------------------------------------------------------------ tests
async def test_link_packet_creates_entities(hass: HomeAssistant, bt_mocks) -> None:
    entry = await setup(hass)
    hub = entry.runtime_data
    hub._transport = MagicMock()

    hub.handle_link_datagram(link_packet(), ("192.168.1.50", 7878))
    await hass.async_block_till_done()

    assert float(state(hass, "internal_temperature").state) == 40.0
    assert float(state(hass, "ambient_temperature").state) == 150.0
    assert float(state(hass, "target_temperature").state) == 57.0
    assert state(hass, "cook_state").state == "started"
    assert state(hass, "_cook").state == "Brisket"
    assert state(hass, "_battery").state == "80"
    assert state(hass, "booster_battery").state == "95"
    assert state(hass, "connection").state == "meater_link"
    assert float(state(hass, "time_remaining").state) == 20.0  # minutes

    # firmware arrives with the first packet, after the device was created
    from homeassistant.helpers import device_registry as dr
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{PROBE_ID:016X}"), entry.entry_id
    )
    assert device.sw_version == "v2.0.1"
    assert device.model == "MEATER 2 / Pro probe"

    # update
    hub.handle_link_datagram(link_packet(internal_c=45.5), ("192.168.1.50", 7878))
    await hass.async_block_till_done()
    assert float(state(hass, "internal_temperature").state) == 45.5

    # subscription goes to broadcast and to the known master
    hub._subscribe()
    targets = [c.args[1] for c in hub._transport.sendto.call_args_list]
    assert ("255.255.255.255", 7878) in targets and ("192.168.1.50", 7878) in targets
    sent = p.parse_message(hub._transport.sendto.call_args_list[0].args[0])
    assert p.parse_message(sent[1][0])[1] == [p.LINK_ID]

    # own packets and garbage are ignored
    hub.handle_link_datagram(b"\x00\x01garbage", ("192.168.1.9", 7878))
    assert await hass.config_entries.async_unload(entry.entry_id)


class FakeChar(SimpleNamespace):
    pass


class FakeClient:
    def __init__(self, values):
        self.values = values
        self.notify = {}
        self.is_connected = True
        svc = MagicMock()
        svc.get_characteristic.side_effect = lambda u: FakeChar(uuid=u) if u in values or u in (p.CHR_TEMPERATURE,) else None
        self.services = MagicMock()
        self.services.get_service.side_effect = lambda u: svc if u == p.SVC_PLUS_V2 else None

    async def read_gatt_char(self, c):
        uuid = c if isinstance(c, str) else c.uuid
        if uuid not in self.values:
            from bleak.exc import BleakError
            raise BleakError("nope")
        return bytearray(self.values[uuid])

    async def start_notify(self, c, cb):
        self.notify[c.uuid] = cb

    async def disconnect(self):
        self.is_connected = False


async def test_bluetooth_booster(hass: HomeAssistant, bt_mocks) -> None:
    entry = await setup(hass)
    hub = entry.runtime_data
    client = FakeClient(
        {
            p.CHR_FIRMWARE: b"v1.2.3",
            p.CHR_REPEATER_PROBE_INFO: bytes([16]) + PROBE_ID.to_bytes(8, "big") + b"v2.0.1".ljust(15, b"\x00"),
            p.CHR_REPEATER_PROBE_STATE: bytes([0]),
            p.CHR_REPEATER_BATTERY: bytes([88, 0, 0]),
            p.CHR_BATTERY: bytes([70, 0x10, 0x0E, 0, 0]),
        }
    )
    adv = SimpleNamespace(
        address="AA:BB:CC:DD:EE:FF",
        manufacturer_data={p.COMPANY_ID: bytes([113]) + BOOSTER_ID.to_bytes(8, "little")},
    )
    with (
        patch("custom_components.meater_local.hub.bluetooth.async_ble_device_from_address", return_value=MagicMock()),
        patch("custom_components.meater_local.hub.establish_connection", return_value=client),
    ):
        bt_mocks[0](adv, None)
        for _ in range(5):
            await asyncio.sleep(0)
        await hass.async_block_till_done(wait_background_tasks=False)

        assert p.CHR_TEMPERATURE in client.notify
        # 5 internal sensors (60.5, 58, 55, 50, 45 C) + raw ambient 150 C, 1/32 degC
        payload = struct.pack("<6h", int(60.5 * 32), 58 * 32, 55 * 32, 50 * 32, 45 * 32, 150 * 32)
        client.notify[p.CHR_TEMPERATURE](None, bytearray(payload))
        await hass.async_block_till_done(wait_background_tasks=False)

        assert float(state(hass, "internal_temperature").state) == 45.0  # lowest sensor
        assert float(state(hass, "ambient_temperature").state) == 171.0  # 45 + (150-45)*1.2
        assert state(hass, "_battery").state == "70"
        assert state(hass, "booster_battery").state == "88"
        assert state(hass, "booster_probe_state").state == "connected"
        assert state(hass, "connection").state == "bluetooth"
        assert float(state(hass, "sensor_5").state) == 45.0  # per-sensor temps enabled by default
        # cook data only exists via MEATER Link, so those entities aren't created over Bluetooth
        ids = [s.entity_id for s in hass.states.async_all("sensor")]
        for key in ("target_temperature", "peak_temperature", "time_remaining", "cook_state", "_cook"):
            assert not any(i.endswith(key) for i in ids), key
        dev = next(iter(hub.probes.values()))
        assert dev.probe_id == PROBE_ID and dev.parent_id == BOOSTER_ID

        # Docking: booster reports "in charger", probe battery turns to all zeros
        docked = "binary_sensor.meater_2_pro_probe_7788_docked"
        assert hass.states.get(docked).state == "off"
        client.notify[p.CHR_REPEATER_PROBE_STATE](None, bytearray([8]))
        client.notify[p.CHR_BATTERY](None, bytearray(5))
        await hass.async_block_till_done(wait_background_tasks=False)
        assert hass.states.get(docked).state == "on"
        assert state(hass, "_battery").state == "70"  # zeros are "no reading", not 0 %
        assert state(hass, "booster_probe_state").state == "in_charger"
        # remembered, so a session started while docked (probe info all zeros) still works
        assert entry.data["children"] == {f"{BOOSTER_ID:016X}": [f"{PROBE_ID:016X}", 16]}
        assert hub.known_child(BOOSTER_ID) == (PROBE_ID, 16)

        # While Bluetooth holds it, a second advertisement doesn't open another session
        bt_mocks[0](adv, None)
        assert len(hub._sessions) == 1
        # ...nor does the probe advertising on its own address while the booster relays it
        probe_adv = SimpleNamespace(
            address="11:22:33:44:55:66",
            manufacturer_data={p.COMPANY_ID: bytes([16]) + PROBE_ID.to_bytes(8, "little")},
        )
        bt_mocks[0](probe_adv, None)
        assert list(hub._sessions) == ["AA:BB:CC:DD:EE:FF"]

        # Switch off -> disconnect, release for the app
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": "switch.meater_local_bluetooth_connection"}, blocking=True
        )
        for _ in range(5):
            await asyncio.sleep(0)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert not client.is_connected
        assert hub._sessions == {}
        assert entry.options["bluetooth"] is False
        bt_mocks[0](adv, None)
        assert hub._sessions == {}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_link_preferred_over_bluetooth(hass: HomeAssistant, bt_mocks) -> None:
    """If the phone app is serving the probe over MEATER Link, don't grab it via BLE."""
    entry = await setup(hass)
    hub = entry.runtime_data
    hub.handle_link_datagram(link_packet(), ("192.168.1.50", 7878))
    adv = SimpleNamespace(
        address="AA:BB:CC:DD:EE:FF",
        manufacturer_data={p.COMPANY_ID: bytes([113]) + BOOSTER_ID.to_bytes(8, "little")},
    )
    bt_mocks[0](adv, None)
    assert hub._sessions == {}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_config_flow(hass: HomeAssistant, bt_mocks) -> None:
    hass.config.components.add("bluetooth_adapters")
    hass.config.components.add("bluetooth")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert result["data"]["client_id"]
