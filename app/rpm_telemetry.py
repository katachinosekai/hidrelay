"""Loopback UDP RPM, driver aid, pit limiter, DRS and flag telemetry for Assetto Corsa, F1,
Forza, DiRT Rally 2.0, EA WRC, OutGauge (Live for Speed, BeamNG.drive) and custom helpers (docs/telemetry-input.md)."""

import configparser
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import time


AC_PORT = 9996
MAX_RPM = 30000
_POLL_INTERVAL = 0.1
_AC_RETRY_INTERVAL = 1.0
_AC_STREAM_TIMEOUT = 1.0
_AC_HANDSHAKE, _AC_SUBSCRIBE, _AC_DISMISS = (
    struct.pack("<iii", 1, 1, operation) for operation in (0, 1, 3)
)
_CAR_ID = re.compile(r"[A-Za-z0-9_-]{1,50}")
_MAX_ENGINE_INI = 128 * 1024
_UINT32 = struct.Struct("<I")

# Kunos RTCarInfo defines in-action flags separately from enabled flags.
# https://docs.google.com/document/d/1KfkZiIluXZ6mMhLWfDX1qAGbvhGRC3ZUzjVIt5FQpp4/pub
# RTCarInfo has no DRS or race flag field, and isEngineLimiterOn is not
# documented as the pit limiter, so AC reports only ABS and TC.
_AC_BUTTON_FLAGS = ((21, "ABS"), (22, "Traction Control"))


# Packet layouts cross-checked against the moza-rev implementation:
# https://github.com/francisdb/moza-rev/tree/6a3cf66c734dde29126e6d9b296adeab4479d005/src
def _ac_car_id(packet):
    if len(packet) != 408:
        return None
    try:
        # The first of four 50-character UTF-16LE fields. AC can pad with %.
        car = packet[:100].decode("utf-16-le").split("\0", 1)[0].split("%", 1)[0]
    except UnicodeError:
        return None
    return car if _CAR_ID.fullmatch(car) else None


def _ac_rpm(packet):
    if len(packet) != 328 or packet[:1] != b"a" or _UINT32.unpack_from(packet, 4)[0] != len(packet):
        return None
    rpm = struct.unpack_from("<f", packet, 68)[0]
    return round(rpm) if 0 <= rpm <= MAX_RPM else None


@contextmanager
def _open_car_data(path):
    # The file can change between the lookup and open when a mod is updated.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Car data is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def _engine_limiter(data):
    ini = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";", "#"), strict=False)
    try:
        ini.read_string(data.decode("utf-8-sig", errors="surrogateescape"))
        value = ini["ENGINE_DATA"]["LIMITER"].split(";", 1)[0].split("#", 1)[0]
        limiter = float(value)
    except (configparser.Error, KeyError, ValueError):
        return None
    return round(limiter) if 1 <= limiter <= MAX_RPM else None


def _ac_redline(cars, car):
    engine = cars / car / "data" / "engine.ini"
    try:
        with _open_car_data(engine) as stream:
            data = stream.read(_MAX_ENGINE_INI + 1)
    except OSError:
        return None
    return _engine_limiter(data) if data and len(data) <= _MAX_ENGINE_INI else None


def _receive(client):
    try:
        return client.recv(4096)
    except (TimeoutError, ConnectionRefusedError):
        return b""


def _ac_samples(stop, port, max_rpm, include_buttons):
    install = os.environ.get("STEAM_COMPAT_INSTALL_PATH")
    cars = (Path(install) if install else Path.cwd()) / "content" / "cars"
    manual_car = None
    while not stop():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(_POLL_INTERVAL)
            client.connect(("127.0.0.1", port))
            client.send(_AC_HANDSHAKE)
            deadline = time.monotonic() + _AC_RETRY_INTERVAL
            car = None
            while not stop() and time.monotonic() < deadline:
                car = _ac_car_id(_receive(client))
                if car:
                    break
                yield None
            if not car or stop():
                continue

            redline = _ac_redline(cars, car)
            if redline is None and max_rpm is not None:
                if manual_car is None:
                    manual_car = car
                if car == manual_car:
                    redline = max_rpm
            try:
                try:
                    client.send(_AC_SUBSCRIBE)
                except ConnectionRefusedError:
                    yield None
                    continue
                deadline = time.monotonic() + _AC_STREAM_TIMEOUT
                while not stop() and time.monotonic() < deadline:
                    packet = _receive(client)
                    rpm = _ac_rpm(packet)
                    if rpm is not None:
                        deadline = time.monotonic() + _AC_STREAM_TIMEOUT
                    if stop():
                        break
                    if rpm is None:
                        yield None
                    elif include_buttons:
                        buttons = frozenset(label for offset, label in _AC_BUTTON_FLAGS if packet[offset] == 1)
                        yield rpm, redline, buttons, None
                    else:
                        yield (rpm, redline) if redline is not None else None
            finally:
                with suppress(OSError):
                    client.send(_AC_DISMISS)


# ---------------------------------------------------------------------------
# Passive UDP sources. The game sends to 127.0.0.1; we only listen and never
# reply. Each parser takes one datagram and returns (rpm, redline or None,
# frozenset of active button labels, flag name or None) or None for anything
# malformed. Button labels and flag names are those gts_rpm acts on.
# ---------------------------------------------------------------------------
CUSTOM_PORT = 20800
DEFAULT_PORTS = {"f1": 20777, "forza": 5300, "dirt-rally-2": 20777, "ea-wrc": 20777, "outgauge": 4444,
                 "custom": CUSTOM_PORT}
PASSIVE_SOURCES = frozenset(DEFAULT_PORTS)
_NO_BUTTONS = frozenset()
FLAGS = ("green", "blue", "yellow", "black", "white")
# What lights "DRS" from F1: the DRS flap is open (m_drs) or DRS may be used (m_drsAllowed).
DRS_OPEN = "open"
DRS_ALLOWED = "allowed"
DRS_MODES = (DRS_OPEN, DRS_ALLOWED)


def _rpm_value(value):
    return round(value) if value == value and 0 <= value <= MAX_RPM else None


def _redline_value(value):
    return round(value) if value == value and 1 <= value <= MAX_RPM else None


class _F1Parser:
    """Codemasters/EA F1 22-25 UDP.

    Verified layouts (packed, little-endian):
    - Header: 29 bytes from 2023 (packetFormat u16, gameYear, major, minor,
      packetVersion, packetId u8, sessionUID u64, sessionTime f32, frameId u32,
      overallFrameId u32, playerCarIndex u8 at 27, secondary u8). 24 bytes in
      2021/2022 (no gameYear/overallFrameId; packetId at 5, player at 22).
      https://github.com/MacManley/f1-23-udp (F1 23 spec tables),
      https://gist.github.com/nicosingh/a8d7214392db03cea6f5ac296d8bcf1a (F1 24
      structs), https://docs.rs/cm-telemetry/2.3.1/src/cm_telemetry/f1/f1_2022.rs.html
    - Packet 6 Car Telemetry: 22 x 60 byte cars, engineRPM u16 at +16, then 3
      trailing bytes: 1347 bytes (2022), 1352 (2023+; the 2023 size is stated
      in the F1 23 spec, 2024/2025 use the same struct per the F1 24 gist).
      m_drs u8 at +18 ("0 = off, 1 = on") is reported as "DRS" by default
      (drs="open").
    - Packet 7 Car Status: maxRPM u16 at +17; 47 byte cars (2022, 1058 bytes)
      or 55 byte cars (2023+, 1239 bytes). m_pitLimiterStatus u8 at +4
      ("0 = off, 1 = on") is reported as "Pit Limiter" and m_vehicleFiaFlags
      s8 at +28 ("-1 = invalid/unknown, 0 = none, 1 = green, 2 = blue,
      3 = yellow", plus "4 = red" in 2022) as the flag; red and unknown show
      no flag. With drs="allowed", m_drsAllowed u8 at +22 ("0 = not allowed,
      1 = allowed", after maxRPM u16 +17, idleRPM u16 +19, maxGears u8 +21)
      is reported as "DRS" instead of m_drs. Offsets follow the field order in the F1 23 README and the
      cm-telemetry f1_2022 structs above; both layouts match up to +28.
    The official EA forum posts (forums.ea.com "F1 24/25 UDP Specification")
    were not retrievable (HTTP 403), so 2024/2025 sizes are unconfirmed there;
    mismatched sizes are simply ignored. No in-action ABS/TC flag exists, so no
    ABS/TC labels are reported. Status values are kept until the next status
    packet, like maxRPM.
    """
    _HEADER = struct.Struct("<HBBBBBQfIIBB")      # 2023+
    _HEADER_2022 = struct.Struct("<HBBBBQfIBB")
    # packet format -> (header, telemetry size, status size)
    _SIZES = {2022: (24, 1347, 1058), 2023: (29, 1352, 1239), 2024: (29, 1352, 1239), 2025: (29, 1352, 1239)}
    _FIA_FLAGS = {1: "green", 2: "blue", 3: "yellow"}

    def __init__(self, drs=DRS_OPEN):
        if drs not in DRS_MODES:
            raise ValueError(f"DRS light mode must be one of: {', '.join(DRS_MODES)}")
        self.drs_allowed_mode = drs == DRS_ALLOWED
        self.max_rpm = None
        self.pit_limiter = False
        self.drs_allowed = False
        self.flag = None

    def __call__(self, packet):
        if len(packet) < 24:
            return None
        fmt = struct.unpack_from("<H", packet)[0]
        if fmt not in self._SIZES:
            return None
        header, telemetry_size, status_size = self._SIZES[fmt]
        if fmt == 2022:
            packet_id, player = packet[5], packet[22]
        else:
            packet_id, player = packet[6], packet[27]
        if player >= 22:
            return None
        if packet_id == 7 and len(packet) == status_size:
            car = header + player * ((status_size - header) // 22)
            self.max_rpm = _redline_value(struct.unpack_from("<H", packet, car + 17)[0])
            self.pit_limiter = packet[car + 4] == 1
            self.drs_allowed = packet[car + 22] == 1
            self.flag = self._FIA_FLAGS.get(struct.unpack_from("<b", packet, car + 28)[0])
            return None
        if packet_id != 6 or len(packet) != telemetry_size:
            return None
        car = header + player * 60
        rpm = _rpm_value(struct.unpack_from("<H", packet, car + 16)[0])
        if rpm is None:
            return None
        drs = self.drs_allowed if self.drs_allowed_mode else packet[car + 18] == 1
        lights = frozenset(label for label, on in (("Pit Limiter", self.pit_limiter), ("DRS", drs)) if on)
        return rpm, self.max_rpm, lights, self.flag


def _forza(packet):
    """Forza Data Out ("Sled"/"Dash"), packed little-endian.

    Layout from the Forza Motorsport 7 Data Out feature details and the
    community struct '<iI27f4i20f5i' (232 bytes, Sled):
    https://gist.github.com/makvoid/759f7b8027e4b73e26bb979b0b25901f
    IsRaceOn s32 at 0, TimestampMS u32 at 4, EngineMaxRpm f32 at 8,
    EngineIdleRpm f32 at 12, CurrentEngineRpm f32 at 16. Dash adds fields to
    311 bytes (FM7) or 324 (Horizon 4/5, same gist). 331 bytes (Forza
    Motorsport 2023) is from a user report at
    https://forums.forza.net/t/data-out-feature-in-forza-motorsport/651333.
    The official Turn 10 page (support.forza.net Data Out Documentation) was
    not retrievable (HTTP 403). Only frames with IsRaceOn == 1 are used.
    """
    if len(packet) not in (232, 311, 324, 331):
        return None
    race_on, _, max_rpm, _, rpm = struct.unpack_from("<iIfff", packet)
    if race_on != 1:
        return None
    rpm = _rpm_value(rpm)
    return None if rpm is None else (rpm, _redline_value(max_rpm), _NO_BUTTONS, None)


def _dirt_rally_2(packet):
    """DiRT Rally / DiRT Rally 2.0 "extradata=3" UDP, little-endian floats.

    RPM is float 37 (byte 148), "Speed of Engine [rpm / 10]", and max RPM is
    float 63 (byte 252), "Maximum rpm / 10", so both are multiplied by 10:
    https://steamcommunity.com/app/310560/discussions/0/481115363869500839
    Byte offset 148 for rpms is independently confirmed by the cm-telemetry
    parser, which also rejects packets under 256 bytes:
    https://docs.rs/cm-telemetry/2.3.1/src/cm_telemetry/dirt/rally2.rs.html
    The x10 correction is also recorded in the WRC Telemetry tool changelog
    (https://www.overtake.gg/downloads/wrc-telemetry-patch.38991/). The max RPM
    field has only the Steam table as a source. Packets are 256 bytes
    (64 floats, Steam table) or 264 (66 floats, simapi PR #19).
    """
    if len(packet) not in (256, 264):
        return None
    rpm, max_rpm = struct.unpack_from("<f", packet, 148)[0], struct.unpack_from("<f", packet, 252)[0]
    rpm = _rpm_value(rpm * 10)
    return None if rpm is None else (rpm, _redline_value(max_rpm * 10), _NO_BUTTONS, None)


def _ea_wrc(packet):
    """EXPERIMENTAL: EA SPORTS WRC custom UDP, community "CustomUpdate" layout.

    The game's packet is whatever channels the user's telemetry JSON lists, and
    EA's own readme/structure files were not available to verify against. This
    assumes the channel order and offsets published at
    https://carlosalmeida4.github.io/posts/udpeasportswrc (session_update:
    packet_4cc 0, packet_uid 4, ... vehicle_engine_rpm_max 173,
    vehicle_engine_rpm_idle 177, vehicle_engine_rpm_current 181), with the
    RPM channels read as float32 (the article does not state wire types).
    Packets shorter than 185 bytes are rejected; a live check is required.
    """
    if not 185 <= len(packet) <= 512:
        return None
    max_rpm, _, rpm = struct.unpack_from("<fff", packet, 173)
    rpm = _rpm_value(rpm)
    max_rpm = _redline_value(max_rpm)
    if rpm is None or max_rpm is None or rpm > max_rpm * 1.5:
        return None
    return rpm, max_rpm, _NO_BUTTONS, None


# Live for Speed InSim.txt DL_ enum, bit numbers: DL_SHIFT 0, DL_FULLBEAM 1,
# DL_HANDBRAKE 2, DL_PITSPEED 3, DL_TC 4, ..., DL_ABS 10, DL_SPARE 11
# (https://lfs.net/programmer/insim; BeamNG sets ABS/TC while active:
# https://www.beamng.com/goto/post?id=1072649). DL_PITSPEED is the
# "pit speed limiter" light. OutGauge carries no DRS or race flag field.
_OUTGAUGE_BUTTONS = ((16, "Traction Control"), (1024, "ABS"), (8, "Pit Limiter"))


def _outgauge(packet):
    """OutGauge (Live for Speed, BeamNG.drive): 92 bytes, or 96 with an ID.

    OutGaugePack from InSim.txt (https://lfs.net/programmer/insim): Time u32 0,
    Car[4] 4, Flags u16 8, Gear u8 10, PLID u8 11, Speed f32 12, RPM f32 16,
    Turbo 20, EngTemp 24, Fuel 28, OilPressure 32, OilTemp 36, DashLights u32 40,
    ShowLights u32 44, Throttle 48, Brake 52, Clutch 56, Display1[16] 60,
    Display2[16] 76, optional ID i32 at 92 (offsets derived from the field order).

    RPM is a float32 at offset 16 and ShowLights a uint32 at offset 44. The
    packet carries no redline, so the manual limit is the redline source.
    """
    if len(packet) not in (92, 96):
        return None
    rpm = _rpm_value(struct.unpack_from("<f", packet, 16)[0])
    if rpm is None:
        return None
    lights = struct.unpack_from("<I", packet, 44)[0]
    return rpm, None, frozenset(label for bit, label in _OUTGAUGE_BUTTONS if lights & bit), None


# Custom telemetry: one UTF-8 JSON object per datagram, documented in docs/telemetry-input.md.
# Light names are the button labels the other readers report and the GTS output acts on.
CUSTOM_MAX_PACKET = 512
CUSTOM_LIGHTS = frozenset({"ABS", "Traction Control", "Pit Limiter", "DRS"})


def _reject_constant(name):
    raise ValueError(f"Non-finite number {name}")


def _number(value):
    # bool is an int subclass; JSON true/false must not pass as 1/0.
    return value if type(value) in (int, float) else None


def _custom(packet):
    """Custom JSON packet: {"v": 1, "rpm": 6500, "redline": 8000, "lights": ["ABS"], "flag": "yellow"}.

    Datagrams over 512 bytes, invalid UTF-8 or JSON, non-objects, versions other
    than 1, NaN/Infinity, booleans or other wrong types, out-of-range values and
    flags other than FLAGS or null are dropped. Unknown keys and unknown light
    names are ignored. Without a redline the manual limit applies. "flag" was
    added to version 1 as an optional key, so older helpers stay valid.
    """
    if len(packet) > CUSTOM_MAX_PACKET:
        return None
    try:
        data = json.loads(packet.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if type(data) is not dict or type(data.get("v")) is not int or data["v"] != 1:
        return None
    rpm = _number(data.get("rpm"))
    rpm = None if rpm is None else _rpm_value(rpm)
    if rpm is None:
        return None
    redline = None
    if "redline" in data:
        redline = _number(data["redline"])
        redline = None if redline is None else _redline_value(redline)
        if redline is None:
            return None
    lights = data.get("lights", [])
    if type(lights) is not list or any(type(light) is not str for light in lights):
        return None
    flag = data.get("flag")
    if flag is not None and (type(flag) is not str or flag not in FLAGS):
        return None
    return rpm, redline, CUSTOM_LIGHTS.intersection(lights), flag


def _passive_parser(source, drs=DRS_OPEN):
    return {"f1": lambda: _F1Parser(drs), "forza": lambda: _forza, "dirt-rally-2": lambda: _dirt_rally_2,
            "ea-wrc": lambda: _ea_wrc, "outgauge": lambda: _outgauge, "custom": lambda: _custom}[source]()


def _passive_samples(stop, source, port, max_rpm, include_buttons, drs):
    parse = _passive_parser(source, drs)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.settimeout(_POLL_INTERVAL)
        server.bind(("127.0.0.1", port))
        while not stop():
            try:
                packet = server.recv(4096)
            except TimeoutError:
                yield None
                continue
            if stop():
                break
            sample = parse(packet)
            if sample is None:
                yield None
                continue
            rpm, redline, buttons, flag = sample
            if redline is None:
                redline = max_rpm
            if include_buttons:
                yield rpm, redline, buttons, flag
            else:
                yield (rpm, redline) if redline is not None else None


def rpm_samples(source, stop, *, max_rpm=None, port=None, include_buttons=False, drs=DRS_OPEN):
    """Yield (current RPM, redline RPM) or None while no usable data arrives.

    With include_buttons, yield (current RPM, redline RPM or None, active
    button labels as a frozenset, flag name from FLAGS or None) for every
    valid telemetry frame. Drs picks what lights "DRS" from F1 (DRS_MODES);
    other sources ignore it.
    Stop accepts a callable or an Event. Close the iterator to release the
    socket immediately when the consumer stops before requesting another sample.
    """
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("Telemetry UDP port must be an integer from 1 to 65535")
    if max_rpm is not None:
        if source != "ac" and source not in PASSIVE_SOURCES:
            raise ValueError("A manual RPM limit is not supported for this source")
        if type(max_rpm) is not int or not 1 <= max_rpm <= MAX_RPM:
            raise ValueError(f"Manual RPM limit must be an integer from 1 to {MAX_RPM}")
    if drs not in DRS_MODES:
        raise ValueError(f"DRS light mode must be one of: {', '.join(DRS_MODES)}")
    stopped = stop.is_set if hasattr(stop, "is_set") else stop
    if source == "ac":
        yield from _ac_samples(stopped, port or AC_PORT, max_rpm, include_buttons)
    elif source in PASSIVE_SOURCES:
        yield from _passive_samples(stopped, source, port or DEFAULT_PORTS[source], max_rpm, include_buttons,
                                    drs)
    else:
        raise ValueError(f"Unsupported RPM telemetry source: {source}")
