"""Pure-python MEATER protocol helpers (no Home Assistant imports).

BLE characteristic layouts, product codes and the MEATER Link (UDP 7878,
protobuf) wire format.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import struct

INVALID = -1024

# --------------------------------------------------------------------------- #
# Product codes (MEATERDeviceType.probeNumber)
# --------------------------------------------------------------------------- #
PRODUCT_NAMES: dict[int, str] = {
    0: "MEATER",
    1: "MEATER Block probe 1",
    2: "MEATER Block probe 2",
    3: "MEATER Block probe 3",
    4: "MEATER Block probe 4",
    5: "MEATER (Thermomix)",
    6: "MEATER (Traeger)",
    8: "MEATER Block",
    16: "MEATER 2 / Pro probe",  # Gen2 probe, shared by MEATER 2 Plus and MEATER Pro
    17: "MEATER Pro Block probe 1",
    18: "MEATER Pro Block probe 2",
    19: "MEATER Pro Block probe 3",
    20: "MEATER Pro Block probe 4",
    21: "MEATER Pro probe (Thermomix)",
    22: "MEATER Pro probe (Traeger)",
    64: "MEATER Amber",
    80: "MEATER Pro (Thermomix)",
    112: "MEATER 2 Plus",
    113: "MEATER Pro",
    128: "MEATER Plus",
    129: "MEATER SE",
    144: "MEATER Pro (Traeger)",
    162: "MEATER Pro Duo",
    164: "MEATER Pro XL",
    177: "MEATER Block (G3, 1 probe)",
    178: "MEATER Block (G3, 2 probes)",
    179: "MEATER Block (G3, 1 Gen2 probe)",
    180: "MEATER Block (G3, 2 Gen2 probes)",
}

# Codes whose BLE temperature characteristic uses the 8-byte 1/16 degC layout.
SIXTEENTH_RESOLUTION = {0, 1, 2, 3, 4, 5, 6, 64, 128, 129}
# Repeaters / boosters that relay a child probe over BLE.
REPEATER_CODES = {112, 113, 128, 129, 80, 144}
BLOCK_CODES = {8, 162, 164, 177, 178, 179, 180}

COOK_STATES = [
    "not_started",
    "configured",
    "started",
    "ready_for_resting",
    "resting",
    "slightly_underdone",
    "finished",
    "slightly_overdone",
    "overcooked",
]

REPEATER_PROBE_STATES = {
    0: "connected",
    1: "disconnected",
    2: "not_paired",
    3: "fetching_cook_setup",
    4: "clearing_history",
    7: "battery_shutdown",
    8: "in_charger",
    9: "upside_down",
    10: "sleeping_no_probe",
    11: "sleeping_no_cook",
}


def product_name(code: int | None) -> str:
    if code is None:
        return "MEATER"
    return PRODUCT_NAMES.get(code, f"MEATER (type {code})")


# --------------------------------------------------------------------------- #
# BLE
# --------------------------------------------------------------------------- #
COMPANY_ID = 891  # 0x037B Apption Labs

SVC_PROBE_G1 = "a75cc7fc-c956-488f-ac2a-2dbc08b63a04"
SVC_PLUS_SE = "49141a23-307f-4e25-ad82-0a3f00d8b90b"
SVC_PLUS_V2 = "c9e2746c-59f1-4e54-a0dd-e1e54555cf8b"
SVC_PROBE_V2 = "dcbb67ca-64fb-41a3-99d1-5d9fd8cf33ca"
TEMPERATURE_SERVICES = (SVC_PROBE_G1, SVC_PLUS_SE, SVC_PLUS_V2, SVC_PROBE_V2)

CHR_TEMPERATURE = "7edda774-045e-4bbf-909b-45d1991a2876"
CHR_BATTERY = "2adb4877-68d8-4884-bd3c-d83853bf27b8"
CHR_FIRMWARE = "00002a26-0000-1000-8000-00805f9b34fb"
CHR_FIRMWARE_SIM = "bfdbccad-224b-4cb6-8b89-0473131a970a"
CHR_REPEATER_PROBE_STATE = "e03c6ccc-2aa7-40a4-8a66-c98b599b737a"
CHR_REPEATER_PROBE_RSSI = "370aabe7-4837-4bee-aadc-cd1836dbce53"
CHR_REPEATER_BATTERY = "22db81c4-d125-4e8f-99a4-3609e4c9a017"
CHR_REPEATER_PROBE_INFO = "1cbff55e-9a06-4721-a178-1e2d84246dd1"


@dataclass
class Advertisement:
    product_code: int
    device_id: int


def parse_manufacturer_data(data: bytes) -> Advertisement | None:
    """Manufacturer data for company 0x037B (company id already stripped)."""
    if len(data) >= 9:
        code = data[0]
        dev_id = int.from_bytes(data[1:9], "little")
        if dev_id and code in PRODUCT_NAMES:
            return Advertisement(code, dev_id)
    if len(data) >= 8:  # first-gen Block: id only
        dev_id = int.from_bytes(data[0:8], "little")
        if dev_id:
            return Advertisement(8, dev_id)
    return None


@dataclass
class Temperatures:
    internal: float | None          # degC, what the app shows (lowest internal sensor)
    ambient: float | None           # degC
    sensors: list[float | None] = field(default_factory=list)


def _s12(lo: int, hi: int) -> int:
    v = hi * 256 + lo
    return v | -4096 if v >= 2048 else v


def decode_temperature(data: bytes, sixteenth: bool) -> Temperatures | None:
    """Decode the 7edda774 temperature characteristic."""
    if sixteenth:
        if len(data) < 6:
            return None
        tip = _s12(data[0], data[1])
        ra = _s12(data[2], data[3])
        oa = _s12(data[4], data[5])
        amb = max(0, tip + int(max(0.0, ((ra - min(48, oa)) * 9424) / 1487.0)))
        return Temperatures(tip / 16, amb / 16, [tip / 16])
    if len(data) < 12:
        return None
    t = list(struct.unpack_from("<5h", data, 0))
    raw_amb = struct.unpack_from("<h", data, 10)[0]
    amb = int(t[4] + (raw_amb - t[4]) * 1.2)
    valid = [x for x in t if x != INVALID]
    return Temperatures(
        min(valid) / 32 if valid else None,
        amb / 32,
        [None if x == INVALID else x / 32 for x in t],
    )


def decode_probe_battery(data: bytes) -> int | None:
    """Decode the 2adb4877 battery characteristic -> percent."""
    if not any(data):
        return None  # a MEATER 2 Plus reports all zeros while the probe is docked
    if len(data) in (3, 5):
        return data[0]
    if len(data) >= 2:
        return min(100, data[1] * 256 + data[0] * 10)
    return None


def decode_repeater_battery(data: bytes) -> int | None:
    if len(data) in (1, 3):
        v = data[0]
        return v if 0 <= v <= 100 else None
    return None


@dataclass
class RepeaterProbeInfo:
    product_code: int
    probe_id: int
    firmware: str


def decode_repeater_probe_info(data: bytes) -> RepeaterProbeInfo | None:
    if len(data) < 24:
        return None
    probe_id = int.from_bytes(data[1:9], "big")  # Java ByteBuffer default order
    fw = data[9:24].split(b"\x00", 1)[0].decode("utf-8", "ignore").strip()
    if not probe_id or not fw:
        return None
    return RepeaterProbeInfo(data[0], probe_id, fw)


# --------------------------------------------------------------------------- #
# Minimal protobuf codec (enough for MEATER Link)
# --------------------------------------------------------------------------- #
class ProtoError(ValueError):
    pass


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise ProtoError("truncated varint")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 70:
            raise ProtoError("varint too long")


def parse_message(buf: bytes) -> dict[int, list]:
    """Return {tag: [raw values]}; length-delimited fields stay as bytes."""
    out: dict[int, list] = {}
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        tag, wt = key >> 3, key & 7
        if wt == 0:
            val, pos = _varint(buf, pos)
        elif wt == 1:
            if pos + 8 > len(buf):
                raise ProtoError("truncated fixed64")
            val = int.from_bytes(buf[pos:pos + 8], "little")
            pos += 8
        elif wt == 2:
            ln, pos = _varint(buf, pos)
            if pos + ln > len(buf):
                raise ProtoError("truncated bytes")
            val = bytes(buf[pos:pos + ln])
            pos += ln
        elif wt == 5:
            if pos + 4 > len(buf):
                raise ProtoError("truncated fixed32")
            val = int.from_bytes(buf[pos:pos + 4], "little")
            pos += 4
        else:
            raise ProtoError(f"unsupported wire type {wt}")
        out.setdefault(tag, []).append(val)
    return out


def _zz(v: int) -> int:
    return (v >> 1) ^ -(v & 1)


def _first(msg: dict[int, list], tag: int, default=None):
    v = msg.get(tag)
    return v[0] if v else default


def _sint(msg, tag, default=None):
    v = _first(msg, tag)
    return default if v is None else _zz(v)


def _sub(msg, tag) -> dict[int, list] | None:
    v = _first(msg, tag)
    return parse_message(v) if isinstance(v, bytes) else None


def _repeated_sint(msg, tag) -> list[int]:
    vals: list[int] = []
    for v in msg.get(tag, []):
        if isinstance(v, bytes):  # packed
            p = 0
            while p < len(v):
                x, p = _varint(v, p)
                vals.append(_zz(x))
        else:
            vals.append(_zz(v))
    return vals


def _enc_varint(v: int) -> bytes:
    out = bytearray()
    v &= (1 << 64) - 1
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _enc_field_varint(tag: int, v: int) -> bytes:
    return _enc_varint(tag << 3) + _enc_varint(v)


def _enc_field_fixed64(tag: int, v: int) -> bytes:
    return _enc_varint((tag << 3) | 1) + (v & ((1 << 64) - 1)).to_bytes(8, "little")


def _enc_field_bytes(tag: int, v: bytes) -> bytes:
    return _enc_varint((tag << 3) | 2) + _enc_varint(len(v)) + v


# --------------------------------------------------------------------------- #
# MEATER Link
# --------------------------------------------------------------------------- #
LINK_PORT = 7878
LINK_ID = 21578
LINK_MAJOR = 17
LINK_MINOR = 8
LINK_MAJOR_LEGACY_V2 = 12
MASTER_TYPE_ANDROID = 2
# What we tell masters about ourselves (SubscriptionMessage deviceInfo / appVersion / osVersion).
CLIENT_NAME = b"Home Assistant"
CLIENT_VERSION = b"meater_local 0.1.0"  # keep in sync with manifest.json
CLIENT_OS = b"HA"


def build_subscription(sender_id: int, message_number: int) -> bytes:
    header = (
        _enc_field_varint(1, LINK_ID)
        + _enc_field_varint(2, LINK_MAJOR)
        + _enc_field_varint(3, LINK_MINOR)
        + _enc_field_varint(4, message_number)
        + _enc_field_fixed64(5, sender_id)
    )
    sub = (
        _enc_field_varint(2, MASTER_TYPE_ANDROID)
        + _enc_field_bytes(4, CLIENT_NAME)
        + _enc_field_bytes(5, CLIENT_VERSION)
        + _enc_field_bytes(6, CLIENT_OS)
    )
    return _enc_field_bytes(1, header) + _enc_field_bytes(2, sub)


@dataclass
class LinkProbe:
    probe_id: int
    product_code: int
    parent_id: int | None
    connected: bool
    firmware: str | None
    battery: int | None
    internal: float | None
    ambient: float | None
    peak: float | None
    sensors: list[float | None]
    target: float | None
    cook_state: str | None
    cook_name: str | None
    remaining: int | None      # seconds, None = estimating / unknown
    elapsed: int | None        # seconds
    total_remaining: int | None
    repeater_battery: int | None = None


@dataclass
class LinkPacket:
    sender_id: int
    major: int
    message_number: int
    master_type: int | None
    probes: list[LinkProbe]


def _t32(v: int | None) -> float | None:
    if v is None or v == INVALID:
        return None
    return round(v / 32, 2)


def _secs(v: int | None) -> int | None:
    if v is None or v < 0:
        return None
    return v


def parse_link_packet(data: bytes) -> LinkPacket | None:
    """Parse a MEATER Link v3 datagram. Returns None if not a MEATER Link packet."""
    try:
        msg = parse_message(data)
        header = _sub(msg, 1)
        if header is None or _first(header, 1) != LINK_ID:
            return None
        major = _first(header, 2, 0)
        pkt = LinkPacket(
            sender_id=_first(header, 5, 0),
            major=major,
            message_number=_first(header, 4, 0),
            master_type=None,
            probes=[],
        )
        if major != LINK_MAJOR:
            return pkt  # legacy / unknown version: header only
        master = _sub(msg, 3)
        if master is None:
            return pkt
        pkt.master_type = _first(master, 1)
        devices = [parse_message(raw) for raw in master.get(3, [])]
        parent_battery = {
            _first(dev, 5, 0): _first(_sub(dev, 7) or {}, 2)
            for dev in devices
            if _sub(dev, 1) is None
        }
        for dev in devices:
            probe = _sub(dev, 1)
            if probe is None:
                continue
            setup = _sub(probe, 3) or {}
            status = _sub(probe, 4) or {}
            charge = _sub(dev, 7) or {}
            state = _first(setup, 2)
            fw = _first(dev, 8)
            name = _first(setup, 9)
            parent = _first(probe, 1)
            pkt.probes.append(
                LinkProbe(
                    probe_id=_first(dev, 5, 0),
                    product_code=_first(dev, 6, 0),
                    parent_id=parent or None,
                    connected=_first(dev, 9, 0) == 1,
                    firmware=fw.decode("utf-8", "ignore") if fw else None,
                    battery=_first(charge, 2),
                    internal=_t32(_sint(status, 1)),
                    ambient=_t32(_sint(status, 2)),
                    peak=_t32(_sint(status, 3)),
                    sensors=[_t32(v) for v in _repeated_sint(status, 7)],
                    target=_t32(_sint(setup, 3)) if state else None,
                    cook_state=COOK_STATES[state] if state is not None and state < len(COOK_STATES) else None,
                    cook_name=name.decode("utf-8", "ignore") if name else None,
                    remaining=_secs(_sint(status, 4)),
                    elapsed=_secs(_first(status, 5)),
                    total_remaining=_secs(_sint(status, 6)),
                    repeater_battery=parent_battery.get(parent) if parent else None,
                )
            )
        return pkt
    except (ProtoError, IndexError, UnicodeDecodeError):
        return None
