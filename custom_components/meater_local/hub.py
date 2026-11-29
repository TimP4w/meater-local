"""MEATER Local hub: MEATER Link (UDP) listener + Bluetooth client."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import socket
import time
from typing import Any

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from . import protocol as p
from .const import (
    AVAILABILITY_INTERVAL,
    DOMAIN,
    LINK_FRESH_FOR,
    SIGNAL_BLE_STATE,
    SIGNAL_LINK_PROBE,
    SIGNAL_NEW_PROBE,
    SIGNAL_PROBE_UPDATE,
    SOURCE_BLUETOOTH,
    SOURCE_LINK,
    STALE_AFTER,
    SUBSCRIBE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

RECONNECT_BACKOFF = 15.0


@dataclass
class ProbeState:
    probe_id: int
    product_code: int | None = None
    firmware: str | None = None
    parent_id: int | None = None
    parent_code: int | None = None
    source: str | None = None
    last_update: float = 0.0  # last temperature / battery measurement
    last_seen: float = 0.0  # last data of any kind (e.g. booster state while docked)
    last_link_update: float = 0.0
    # True once MEATER Link has served this probe (cook data exists only there)
    has_link_data: bool = False
    # live values
    internal: float | None = None
    ambient: float | None = None
    peak: float | None = None
    sensors: list[float | None] = field(default_factory=list)
    battery: int | None = None
    repeater_battery: int | None = None
    repeater_probe_state: str | None = None
    # only available via MEATER Link (cook set up in the app)
    target: float | None = None
    cook_state: str | None = None
    cook_name: str | None = None
    remaining: int | None = None
    elapsed: int | None = None
    total_remaining: int | None = None

    @property
    def id_hex(self) -> str:
        return f"{self.probe_id:016X}"

    @property
    def fresh(self) -> bool:
        return time.monotonic() - self.last_update < STALE_AFTER

    @property
    def seen_recently(self) -> bool:
        return time.monotonic() - self.last_seen < STALE_AFTER

    def clear_link_only(self) -> None:
        self.target = self.cook_state = self.cook_name = None
        self.remaining = self.elapsed = self.total_remaining = None
        self.peak = None


class _LinkProtocol(asyncio.DatagramProtocol):
    def __init__(self, hub: MeaterHub) -> None:
        self._hub = hub

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._hub.handle_link_datagram(data, addr)

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("MEATER Link socket error: %s", exc)


class MeaterHub:
    """Owns all probe state for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client_id: int) -> None:
        self.hass = hass
        self.entry = entry
        self.client_id = client_id
        self.probes: dict[int, ProbeState] = {}
        self.ble_enabled: bool = entry.options.get("bluetooth", True)
        self._transport: asyncio.DatagramTransport | None = None
        self._msg_no = 1
        self._masters: dict[str, float] = {}  # ip -> last seen
        self._sessions: dict[str, _BleSession] = {}
        self._last_attempt: dict[str, float] = {}
        self._unsubs: list[Any] = []
        self._reported_fw: dict[int, str] = {}  # probe_id -> sw_version written to device registry

    # ------------------------------------------------------------------ setup
    async def async_start(self) -> None:
        await self._start_link()
        self._unsubs.append(
            async_track_time_interval(self.hass, self._subscribe, SUBSCRIBE_INTERVAL)
        )
        self._unsubs.append(
            async_track_time_interval(self.hass, self._tick, AVAILABILITY_INTERVAL)
        )
        self._unsubs.append(
            bluetooth.async_register_callback(
                self.hass,
                self._on_advertisement,
                bluetooth.BluetoothCallbackMatcher(
                    manufacturer_id=p.COMPANY_ID, connectable=True
                ),
                bluetooth.BluetoothScanningMode.ACTIVE,
            )
        )
        self._subscribe()

    @callback
    def async_scan_existing(self) -> None:
        """Try already-known advertisements (call after platforms are set up)."""
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            if p.COMPANY_ID in info.manufacturer_data:
                self._on_advertisement(info, bluetooth.BluetoothChange.ADVERTISEMENT)

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        await self._disconnect_all()
        if self._transport:
            self._transport.close()
            self._transport = None

    async def _start_link(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        try:
            sock.bind(("", p.LINK_PORT))
        except OSError as err:
            sock.close()
            _LOGGER.error(
                "Cannot bind UDP port %s for MEATER Link (%s); only Bluetooth will work",
                p.LINK_PORT,
                err,
            )
            return
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: _LinkProtocol(self), sock=sock
        )

    # ------------------------------------------------------------ MEATER Link
    @callback
    def _subscribe(self, _now=None) -> None:
        if not self._transport:
            return
        pkt = p.build_subscription(self.client_id, self._msg_no)
        self._msg_no = (self._msg_no + 1) & 0xFFFFFFFF or 1
        try:
            self._transport.sendto(pkt, ("255.255.255.255", p.LINK_PORT))
            # Also unicast to known masters in case broadcasts are filtered.
            now = time.monotonic()
            for ip, seen in list(self._masters.items()):
                if now - seen > 300:
                    del self._masters[ip]
                else:
                    self._transport.sendto(pkt, (ip, p.LINK_PORT))
        except OSError as err:
            _LOGGER.debug("MEATER Link subscribe failed: %s", err)

    @callback
    def handle_link_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        pkt = p.parse_link_packet(data)
        if pkt is None or pkt.sender_id == self.client_id:
            return
        if pkt.major != p.LINK_MAJOR:
            _LOGGER.debug(
                "Ignoring MEATER Link v%s packet from %s (only v%s supported)",
                pkt.major, addr[0], p.LINK_MAJOR,
            )
            return
        if pkt.master_type is None:
            return
        self._masters[addr[0]] = time.monotonic()
        now = time.monotonic()
        for lp in pkt.probes:
            if not lp.probe_id:
                continue
            st, new = self._get_probe(lp.probe_id, lp.product_code)
            if not lp.connected:
                # Master knows the probe but isn't connected to it right now.
                st.firmware = lp.firmware or st.firmware
                if new:
                    self._announce(st)
                self._notify(st)
                continue
            st.product_code = lp.product_code
            st.firmware = lp.firmware or st.firmware
            st.parent_id = lp.parent_id
            st.source = SOURCE_LINK
            st.last_update = st.last_seen = st.last_link_update = now
            st.internal = lp.internal
            st.ambient = lp.ambient
            st.peak = lp.peak
            st.sensors = lp.sensors or st.sensors
            st.battery = lp.battery
            st.repeater_battery = lp.repeater_battery
            st.target = lp.target
            st.cook_state = lp.cook_state
            st.cook_name = lp.cook_name
            st.remaining = lp.remaining
            st.elapsed = lp.elapsed
            st.total_remaining = lp.total_remaining
            if new:
                st.has_link_data = True
                self._announce(st)
            elif not st.has_link_data:
                st.has_link_data = True
                async_dispatcher_send(self.hass, SIGNAL_LINK_PROBE, st)
            self._notify(st)

    # -------------------------------------------------------------- Bluetooth
    @callback
    def _on_advertisement(
        self,
        info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        data = info.manufacturer_data.get(p.COMPANY_ID)
        if not data:
            return
        adv = p.parse_manufacturer_data(data)
        if adv is None or adv.product_code in p.BLOCK_CODES:
            return  # Blocks are handled via MEATER Link
        if not self.ble_enabled or info.address in self._sessions:
            return
        if self._link_is_serving(adv.device_id):
            return
        # A docked-out probe keeps advertising on its own address while its booster
        # relays it; connecting to it directly would only fail and hog the adapter.
        if any(s.probe_id == adv.device_id for s in self._sessions.values()):
            return
        now = time.monotonic()
        if now - self._last_attempt.get(info.address, 0) < RECONNECT_BACKOFF:
            return
        self._last_attempt[info.address] = now
        session = _BleSession(self, info.address, adv)
        self._sessions[info.address] = session
        self.entry.async_create_background_task(
            self.hass, session.run(), f"meater_local BLE {info.address}"
        )

    def _link_is_serving(self, device_id: int) -> bool:
        now = time.monotonic()
        for st in self.probes.values():
            if (st.probe_id == device_id or st.parent_id == device_id) and (
                now - st.last_link_update < LINK_FRESH_FOR
            ):
                return True
        return False

    @callback
    def session_ended(self, address: str) -> None:
        self._sessions.pop(address, None)
        self._last_attempt[address] = time.monotonic()
        async_dispatcher_send(self.hass, SIGNAL_BLE_STATE)

    @callback
    def ble_update(self, probe_id: int, product_code: int | None, **values: Any) -> None:
        st, new = self._get_probe(probe_id, product_code)
        now = time.monotonic()
        if now - st.last_link_update > LINK_FRESH_FOR:
            if st.source != SOURCE_BLUETOOTH:
                st.clear_link_only()
            st.source = SOURCE_BLUETOOTH
        for key, val in values.items():
            setattr(st, key, val)
        st.last_seen = now
        if any(k in values for k in ("internal", "ambient", "battery")):
            st.last_update = now
        if new:
            self._announce(st)
        self._notify(st)

    # Booster -> child probe, persisted so a session that starts while the probe
    # is docked (probe info reads as zeros then) still knows which probe it serves.
    def known_child(self, booster_id: int) -> tuple[int, int | None] | None:
        child = self.entry.data.get("children", {}).get(f"{booster_id:016X}")
        return (int(child[0], 16), child[1]) if child else None

    @callback
    def remember_child(self, booster_id: int, probe_id: int, product_code: int | None) -> None:
        children = dict(self.entry.data.get("children", {}))
        value = [f"{probe_id:016X}", product_code]
        if children.get(f"{booster_id:016X}") == value:
            return
        children[f"{booster_id:016X}"] = value
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, "children": children}
        )

    @property
    def ble_connected(self) -> list[str]:
        return [a for a, s in self._sessions.items() if s.connected]

    async def async_set_ble_enabled(self, enabled: bool) -> None:
        self.ble_enabled = enabled
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, "bluetooth": enabled}
        )
        if not enabled:
            await self._disconnect_all()
        else:
            self._last_attempt.clear()
            self.async_scan_existing()
        async_dispatcher_send(self.hass, SIGNAL_BLE_STATE)

    async def _disconnect_all(self) -> None:
        sessions = list(self._sessions.values())
        await asyncio.gather(*(s.stop() for s in sessions), return_exceptions=True)

    # ---------------------------------------------------------------- helpers
    def _get_probe(self, probe_id: int, product_code: int | None) -> tuple[ProbeState, bool]:
        """Return (state, is_new). Callers fill in values, then call _announce if new."""
        st = self.probes.get(probe_id)
        if st is None:
            st = ProbeState(probe_id=probe_id, product_code=product_code)
            self.probes[probe_id] = st
            return st, True
        if product_code is not None and st.product_code is None:
            st.product_code = product_code
        return st, False

    @callback
    def _announce(self, st: ProbeState) -> None:
        # Sent after the first values are set, so entities see parent / firmware info.
        async_dispatcher_send(self.hass, SIGNAL_NEW_PROBE, st)

    @callback
    def _notify(self, st: ProbeState) -> None:
        self._sync_firmware(st)
        async_dispatcher_send(self.hass, SIGNAL_PROBE_UPDATE.format(st.probe_id))

    @callback
    def _sync_firmware(self, st: ProbeState) -> None:
        """Push firmware to the device registry.

        Entities (and so DeviceInfo) are created before the first values arrive,
        and firmware can change later, so DeviceInfo.sw_version alone goes stale.
        """
        if not st.firmware or self._reported_fw.get(st.probe_id) == st.firmware:
            return
        reg = dr.async_get(self.hass)
        device = reg.async_get_device_by_identifier((DOMAIN, st.id_hex), self.entry.entry_id)
        if device is None:  # entities not registered yet; retry on next notify
            return
        reg.async_update_device(device.id, sw_version=st.firmware)
        self._reported_fw[st.probe_id] = st.firmware

    @callback
    def _tick(self, _now=None) -> None:
        for st in self.probes.values():
            self._notify(st)


class _BleSession:
    """One Bluetooth connection to a probe or booster/repeater."""

    def __init__(self, hub: MeaterHub, address: str, adv: p.Advertisement) -> None:
        self.hub = hub
        self.address = address
        self.adv = adv
        self.is_repeater = adv.product_code in p.REPEATER_CODES
        self.probe_id: int | None = None if self.is_repeater else adv.device_id
        self.probe_code: int | None = None if self.is_repeater else adv.product_code
        if self.is_repeater and (child := hub.known_child(adv.device_id)):
            self.probe_id, self.probe_code = child
        self.client: BleakClient | None = None
        self.connected = False
        self._done = asyncio.Event()

    async def run(self) -> None:
        hass = self.hub.hass
        try:
            device = bluetooth.async_ble_device_from_address(hass, self.address, connectable=True)
            if device is None:
                return
            name = f"{p.product_name(self.adv.product_code)} {self.adv.device_id:016X}"
            self.client = await establish_connection(
                BleakClientWithServiceCache,
                device,
                name,
                disconnected_callback=lambda _c: self._done.set(),
                max_attempts=3,
            )
            self.connected = True
            async_dispatcher_send(hass, SIGNAL_BLE_STATE)
            _LOGGER.info("Connected to %s over Bluetooth", name)
            await self._setup()
            await self._done.wait()
        except (BleakError, TimeoutError, asyncio.TimeoutError, OSError) as err:
            _LOGGER.debug("MEATER Bluetooth session %s failed: %s", self.address, err)
        finally:
            self.connected = False
            if self.client and self.client.is_connected:
                try:
                    await self.client.disconnect()
                except BleakError:
                    pass
            self.hub.session_ended(self.address)

    async def stop(self) -> None:
        self._done.set()
        if self.client and self.client.is_connected:
            try:
                await self.client.disconnect()
            except BleakError:
                pass

    async def _setup(self) -> None:
        assert self.client
        client = self.client
        service = next(
            (s for uuid in p.TEMPERATURE_SERVICES if (s := client.services.get_service(uuid))),
            None,
        )
        if service is None:
            _LOGGER.warning("%s has no known MEATER temperature service", self.address)
            self._done.set()
            return

        def char(uuid: str):
            return service.get_characteristic(uuid)

        firmware = await self._read_firmware()
        if not self.is_repeater:
            self._push(firmware=firmware)

        if self.is_repeater:
            await self._read_probe_info()
            if c := char(p.CHR_REPEATER_PROBE_STATE):
                await client.start_notify(c, self._on_repeater_state)
                self._on_repeater_state(None, await client.read_gatt_char(c))
            if c := char(p.CHR_REPEATER_BATTERY):
                await client.start_notify(c, self._on_repeater_battery)
                self._on_repeater_battery(None, await client.read_gatt_char(c))

        if c := char(p.CHR_TEMPERATURE):
            await client.start_notify(c, self._on_temperature)
        if c := char(p.CHR_BATTERY):
            await client.start_notify(c, self._on_battery)
            self._on_battery(None, await client.read_gatt_char(c))

    async def _read_firmware(self) -> str | None:
        assert self.client
        for uuid in (p.CHR_FIRMWARE, p.CHR_FIRMWARE_SIM):
            try:
                raw = await self.client.read_gatt_char(uuid)
                return bytes(raw).split(b"\x00", 1)[0].decode("utf-8", "ignore").strip() or None
            except (BleakError, KeyError, ValueError):
                continue
        return None

    async def _read_probe_info(self) -> None:
        assert self.client
        try:
            raw = await self.client.read_gatt_char(p.CHR_REPEATER_PROBE_INFO)
        except (BleakError, KeyError, ValueError):
            return
        info = p.decode_repeater_probe_info(bytes(raw))
        if info:
            self.probe_id = info.probe_id
            self.probe_code = info.product_code
            self.hub.remember_child(self.adv.device_id, info.probe_id, info.product_code)
            self._push(firmware=info.firmware)

    def _push(self, **values: Any) -> None:
        if self.probe_id is None:
            return
        self.hub.hass.loop.call_soon_threadsafe(self._push_cb, values)

    def _push_cb(self, values: dict[str, Any]) -> None:
        if self.probe_id is None:
            return
        if self.is_repeater:
            values.setdefault("parent_id", self.adv.device_id)
            values.setdefault("parent_code", self.adv.product_code)
        self.hub.ble_update(self.probe_id, self.probe_code, **values)

    # notification handlers ------------------------------------------------
    def _on_temperature(self, _sender, data: bytearray) -> None:
        temps = p.decode_temperature(bytes(data), sixteenth=len(data) < 12)
        if temps:
            self._push(internal=temps.internal, ambient=temps.ambient, sensors=temps.sensors)

    def _on_battery(self, _sender, data: bytearray) -> None:
        val = p.decode_probe_battery(bytes(data))
        if val is not None:
            self._push(battery=val)

    def _on_repeater_battery(self, _sender, data: bytearray) -> None:
        val = p.decode_repeater_battery(bytes(data))
        if val is not None:
            self._push(repeater_battery=val)

    def _on_repeater_state(self, _sender, data: bytearray) -> None:
        if not data:
            return
        state = p.REPEATER_PROBE_STATES.get(data[0], f"state_{data[0]}")
        if state == "connected" and self.probe_id is None:
            self.hub.entry.async_create_background_task(
                self.hub.hass, self._read_probe_info(), "meater_local probe info"
            )
        self._push(repeater_probe_state=state)
