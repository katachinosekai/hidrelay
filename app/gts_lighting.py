"""Read and edit a rim's lighting profile (the GTS, and other tier A rims from rim_lighting).

The same path serves every rim with an editable ``rim_lighting`` entry; the rim
is resolved from the base's rim code. The GTS is physically tested. Every other
rim also needs the per-serial, per-rim "not physically tested" acknowledgement
from ``settings_gate`` before any write.

Safety model (no profile fingerprint):

- The rim is identified from the base's rim code, not from the profile bytes.
- A profile read must pass a structural check (``rim_lighting.check_profile``);
  otherwise lighting stays read-only and names the failing field.
- Writes are read-modify-write: only decoded fields change, every other byte
  (including the undecoded bytes 233, 234 and 235) is copied from a fresh read.
- The complete raw report is backed up before every write.
- The readback is compared semantically: decoded bytes exactly, opaque bytes
  only within the wheel's documented clean-up. A failed readback restores the
  backup and verifies the restore.
- The first read of a wheel shows a preview and asks for confirmation. A small
  per-wheel record (keyed by a hash of the base serial and rim code) then only
  reports "changed since last seen"; it never blocks a write.
"""

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from fcntl import ioctl
from hashlib import sha256
from ipaddress import ip_address
import json
import os
from pathlib import Path
import stat
from struct import pack, unpack_from
from tempfile import NamedTemporaryFile
from threading import Lock
from itertools import chain
from time import sleep
from uuid import uuid4

from alpha_profile import WheelProfile
from bridge_state import reserve_wheel_access
from rim_detection import RimMismatch, live_state, probe_rim, require_rim
import rim_lighting as rl
import settings_gate
from gts_rpm_matrix import RpmPalette, decode_matrix, recolor_matrix, render_matrix
from wheelbase_backups import _private_directory, save_gts_report_backup
from wheelbase_settings import (
    _FIRMWARE_OFFSET, _current_profile, _device, _read_status, _require_same_device, _supports_writes,
)
import rim_capture


RIM = rl.GTS
_GET_PROFILE = 0xC0F14807  # HIDIOCGFEATURE(241)
_SET_PART = 0xC03E4806  # HIDIOCSFEATURE(62)
_PROFILE_ID = rl.PROFILE_ID
_PART_ID = 0x91
_PROFILE_SIZE = rl.PROFILE_SIZE
_PART_PAYLOAD = 60
_PART_COUNT = 4
_REPETITIONS = 3
_PART_INTERVAL = 0.023
_COLOR_OFFSET = 54
_COLOR_MASK = 0xF0
_TRIGGER_MASK = 0x0F
_STAGE_THRESHOLDS = slice(rl.STAGE_THRESHOLDS.start, rl.STAGE_THRESHOLDS.stop)
_REDLINE_THRESHOLD = rl.REDLINE_THRESHOLD
_RPM_MATRIX = slice(RIM.matrix_slots.start, RIM.matrix_slots.stop)
_V3_PREFIX = b"v3 "
_V4_PREFIX = b"v4 "
_JOURNAL_LIMIT = 4096
_RECORD_LIMIT = 256 * 1024
_RECORD_VERSION = 1
_LEGACY_PREFIX = "legacy-enrollment-"
_EFFECTS = {name: index for index, name in enumerate(rl.EFFECTS)}
_COLORS = {name: index << 4 for index, name in enumerate(rl.PALETTE, start=1)}
COLOR_CHOICES = tuple(_COLORS)
EFFECT_CHOICES = tuple(_EFFECTS)
_BUTTON_OFFSETS = RIM.button_offsets
BUTTON_CHOICES = tuple(_BUTTON_OFFSETS)
RPM_STAGE_COUNT = _STAGE_THRESHOLDS.stop - _STAGE_THRESHOLDS.start
_SIMPRO_PORTS = {4010, 56789}
_LISTEN_STATE = "0A"
_FIELD_NAMES = {
    "buttons": "button lighting", "rpm_thresholds": "RPM thresholds", "rpm_redline": "redline threshold",
    "rpm_matrix": "RPM colors", "brightness": "brightness",
}


class ProfileCheckError(ValueError):
    """The profile failed a structural check. Lighting stays read-only.

    ``capture`` holds the raw profile and decoded fields for a capture export.
    """

    def __init__(self, problems, report, rim_code=None, rim=RIM):
        self.problems = tuple(problems)
        self.capture = rl.capture_profile(report, rim, rim_code=rim_code)
        shown = "; ".join(str(problem) for problem in self.problems[:3])
        more = f"; and {len(self.problems) - 3} more" if len(self.problems) > 3 else ""
        super().__init__(f"{rim.family} lighting is read-only because a profile check failed: {shown}{more}. "
                         "Save a profile capture to help add support")


@dataclass(frozen=True)
class ButtonLighting:
    color: str
    effect: str


@dataclass(frozen=True)
class LightingSnapshot:
    color: str
    effect: str
    brightness: int | None
    rpm_thresholds: tuple[int, ...]
    rpm_redline: int
    supports_extended_editing: bool
    _profile: WheelProfile = field(repr=False)
    _node_identity: tuple[int, int, int] = field(repr=False)
    _report: bytes = field(repr=False)
    # Per-LED colours; None marks a colour the matrix does not show.
    rpm_colors: tuple[int | None, ...] | None = None
    rpm_redline_colors: tuple[int | None, ...] | None = None
    rpm_redline_enabled: bool | None = None
    buttons: tuple[ButtonLighting, ...] | None = None
    # The redline on/off switch and stage changes that move it need every LED's colours and row length.
    rpm_palette_editable: bool = False
    first_run: bool = False
    changed_since_last_seen: tuple[str, ...] = ()
    backup: Path | None = field(default=None, compare=False)
    _wheel_key: str = field(default="", repr=False)
    _seed: RpmPalette | None = field(default=None, repr=False)
    rim: rl.RimLighting = field(default=rl.GTS, repr=False)

    @property
    def button_names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.rim.buttons)

    @property
    def needs_untested_ack(self) -> bool:
        """An untested rim whose acknowledgement for this wheelbase serial is still missing."""
        serial = getattr(self._profile, "usb_serial", None)
        return not self.rim.tested and not settings_gate.lighting_acknowledged(self.rim.key, serial)


def primary_button(rim: rl.RimLighting) -> str | None:
    """The button the legacy colour/effect fields address: B4 on the GTS, else the first LED."""
    names = [name for name, _ in rim.buttons]
    return "B4" if "B4" in names else (names[0] if names else None)


def button_label(rim: rl.RimLighting, name: str) -> str:
    if rim.key == "gts":
        from gts_wheel_map import button_label as gts_label
        return gts_label(name)
    return name


def acknowledge_untested(snapshot: "LightingSnapshot") -> None:
    """Record the "not physically tested" acknowledgement for this rim on this wheelbase serial."""
    settings_gate.acknowledge_lighting(snapshot.rim.key, getattr(snapshot._profile, "usb_serial", None))


def untested_warning(snapshot: "LightingSnapshot") -> str:
    return settings_gate.lighting_warning_text(snapshot.rim.family, getattr(snapshot._profile, "usb_serial", None))


@dataclass(frozen=True)
class _PaletteState:
    thresholds: tuple[int, ...]
    palette: RpmPalette

    def report_settings(self) -> bytes:
        return bytes(self.thresholds + (self.palette.threshold,)) + render_matrix(self.palette, self.thresholds)


# ---- files -------------------------------------------------------------------

def _config_root() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config_home.is_absolute():
        config_home = Path.home() / ".config"
    return config_home / "hidrelay"


def enrollment_path() -> Path:
    """The legacy fingerprint enrollment. It is only ever moved into the backups."""
    return _config_root() / "gts-lighting.sha256"


def backup_directory() -> Path:
    return _config_root() / "gts-lighting-backups"


def wheel_records_path() -> Path:
    return _config_root() / "gts-lighting-wheels.json"


def _fsync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def migrate_legacy_enrollment() -> Path | None:
    """Move a legacy gts-lighting.sha256 into the backups as legacy-enrollment-*. Never deletes."""
    path = enrollment_path()
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    directory = _private_directory(backup_directory(), "GTS lighting backup", create=True)
    stamp = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S.%fZ}"
    target = directory / f"{_LEGACY_PREFIX}{stamp}-{uuid4().hex[:8]}.sha256"
    os.rename(path, target)
    _fsync_directory(directory)
    _fsync_directory(path.parent)
    return target


def _read_private(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(f"{path.name} must be a private regular file")
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} is too large")
    return data


def _parse_journal(data: bytes) -> tuple[_PaletteState, ...]:
    """Parse a v3/v4 RPM palette journal from a legacy enrollment (its digest is ignored)."""
    if not data.startswith((_V3_PREFIX, _V4_PREFIX)) or not data.endswith(b"\n"):
        return ()
    try:
        document = json.loads(data[len(_V3_PREFIX):].decode("ascii"))
        entries = document["states"] if type(document) is dict else None
        if type(entries) is not list or not 1 <= len(entries) <= 2:
            return ()
        states = []
        for entry in entries:
            if type(entry) is not dict or entry.keys() != {
                "thresholds", "widths", "normal", "redline", "enabled", "threshold",
            }:
                return ()
            values = [entry[key] for key in ("thresholds", "widths", "normal", "redline")]
            if any(type(items) is not list or any(type(item) is not int for item in items) for items in values):
                return ()
            if type(entry["enabled"]) is not bool or type(entry["threshold"]) is not int:
                return ()
            thresholds, widths, normal, redline = (tuple(items) for items in values)
            state = _PaletteState(thresholds, RpmPalette(widths, normal, redline, entry["enabled"], entry["threshold"]))
            state.report_settings()  # validates every value
            states.append(state)
        return tuple(states)
    except (TypeError, ValueError, KeyError, RecursionError, OverflowError):
        return ()


def _legacy_layouts():
    """RPM layouts from legacy palette journals (moved into the backups), newest first."""
    try:
        names = sorted((entry for entry in os.listdir(backup_directory()) if entry.startswith(_LEGACY_PREFIX)),
                       reverse=True)
    except OSError:
        return
    for name in names:
        try:
            states = _parse_journal(_read_private(backup_directory() / name, _JOURNAL_LIMIT))
        except (OSError, ValueError):
            continue
        for state in states:
            yield state.palette.widths, state.palette.normal, state.palette.redline


def _matrix(rim: rl.RimLighting) -> slice:
    return slice(rim.matrix_slots.start, rim.matrix_slots.stop)


def _matching_seed(report: bytes, layouts, rim: rl.RimLighting = RIM) -> RpmPalette | None:
    """The first saved layout that reproduces the wheel's RPM matrix exactly, or None.

    A seed only fills in what the matrix does not show (row lengths, and colours of
    LEDs that are off or only flash). It never overrides a value the wheel reports.
    """
    matrix = _matrix(rim)
    rev = decode_matrix(report[matrix])
    if rev.prefix is None:
        return None
    thresholds = tuple(report[_STAGE_THRESHOLDS])
    for widths, normal, redline in layouts:
        try:
            palette = RpmPalette(tuple(widths), tuple(normal), tuple(redline), rev.prefix > 0,
                                 report[_REDLINE_THRESHOLD])
            if render_matrix(palette, thresholds) == report[matrix]:
                return palette
        except (TypeError, ValueError):
            continue
    return None


_records_lock = Lock()


def _load_records() -> dict:
    try:
        data = _read_private(wheel_records_path(), _RECORD_LIMIT)
        document = json.loads(data.decode("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}   # informational only; a damaged record is replaced on the next save
    if type(document) is not dict or document.get("version") != _RECORD_VERSION:
        return {}
    wheels = document.get("wheels")
    return wheels if type(wheels) is dict else {}


def _save_records(wheels: dict) -> None:
    path = wheel_records_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = json.dumps({"version": _RECORD_VERSION, "wheels": wheels}, indent=2, sort_keys=True) + "\n"
    temporary = None
    try:
        with NamedTemporaryFile("w", dir=path.parent, prefix=path.name, delete=False, encoding="utf-8") as file:
            temporary = Path(file.name)
            os.fchmod(file.fileno(), 0o600)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _record_wheel(key: str, report: bytes, *, confirm: bool = False, layout: RpmPalette | None = None,
                  rim: rl.RimLighting = RIM) -> None:
    """Remember what this wheel's lighting looked like. Never consulted before a write.

    ``layout`` keeps the RPM row lengths and colours HIDRelay last wrote, so the
    editor can be seeded again while the wheel still matches them.
    """
    now = f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
    with _records_lock:
        wheels = _load_records()
        entry = wheels.get(key)
        if type(entry) is not dict:
            if not confirm:
                return
            entry = {"rim": rim.key, "confirmed": now}
        entry.update(last_seen=now, fields=rl.decode(report, rim))
        if layout is not None:
            entry["rpm_layout"] = {"widths": list(layout.widths), "normal": list(layout.normal),
                                   "redline": list(layout.redline)}
        wheels[key] = entry
        _save_records(wheels)


def _record_layouts(record):
    layout = record.get("rpm_layout") if type(record) is dict else None
    if type(layout) is dict:
        yield layout.get("widths"), layout.get("normal"), layout.get("redline")


def _changes_since_last_seen(record: dict, report: bytes, rim: rl.RimLighting = RIM) -> tuple[str, ...]:
    previous = record.get("fields")
    if type(previous) is not dict:
        return ()
    current = rl.decode(report, rim)
    return tuple(_FIELD_NAMES[name] for name in _FIELD_NAMES if previous.get(name) != current[name])


def wheel_key(profile: WheelProfile, rim_code: int) -> str:
    """Identify a wheel by a hash of its base serial and rim code; the serial itself is never stored."""
    return sha256(f"hidrelay-gts-lighting\0{profile.usb_serial or ''}\0{rim_code}".encode()).hexdigest()


# ---- device ------------------------------------------------------------------

def _check_simpro_closed() -> None:
    # Wine can listen on loopback directly or on a wildcard that includes it.
    # Linux exposes each 32-bit address word in native byte order in /proc.
    for table in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        try:
            with table.open(encoding="ascii") as connections:
                if next(connections, None) is None:
                    raise OSError("Could not verify that SimPro is closed")
                for row in connections:
                    _, local, _, state, *_ = row.split()
                    if state != _LISTEN_STATE:
                        continue
                    address, port = local.split(":")
                    if int(port, 16) not in _SIMPRO_PORTS:
                        continue
                    host = ip_address(b"".join(pack("=I", int(address[i:i + 8], 16))
                                               for i in range(0, len(address), 8)))
                    host = getattr(host, "ipv4_mapped", None) or host
                    if host.is_loopback or host.is_unspecified:
                        raise ValueError("Close SimPro completely before changing GTS lighting")
        except FileNotFoundError:
            if table.name != "tcp6":
                raise


def _verify_firmware(fd: int, profile: WheelProfile) -> None:
    status = _read_status(fd)
    firmware = unpack_from("<H", status, _FIRMWARE_OFFSET)[0]
    if not _supports_writes(profile, firmware):
        raise ValueError("GTS lighting requires the verified Alpha Ultimate firmware v195")


def _node_identity(fd: int) -> tuple[int, int, int]:
    node = os.fstat(fd)
    return node.st_dev, node.st_ino, node.st_rdev


def _get_profile(fd: int) -> bytes:
    report = bytearray(_PROFILE_SIZE)
    report[0] = _PROFILE_ID
    if ioctl(fd, _GET_PROFILE, report, True) != len(report) or report[0] != _PROFILE_ID:
        raise OSError("Incomplete or unexpected GTS lighting profile report")
    return bytes(report)


def _same_profile(first: bytes, second: bytes) -> bool:
    """Equal reads, ignoring bytes 233-235: they are opaque and the wheel changes them on its own."""
    return first[:rl.CLUTCH_VALUE] == second[:rl.CLUTCH_VALUE] and first[rl.OPAQUE_235 + 1:] == second[rl.OPAQUE_235 + 1:]


def _get_stable_profile(fd: int, profile: WheelProfile) -> bytes:
    report = _get_profile(fd)
    if not _same_profile(_get_profile(fd), report):
        raise OSError("The GTS lighting profile is changing. Read GTS lighting again")
    _require_same_device(fd, profile)
    return report


def _rim_code(rim: rl.RimLighting = RIM, node: tuple[int, int, int] | None = None) -> int:
    """Identify the rim from the base's rim code (fails closed), as observed on ``node``."""
    require_rim(rim.family, node=node)
    state = live_state(node)
    if state is None or state.code != rim.rim_code:
        raise RimMismatch(f"The mounted rim is not a {rim.family}; {rim.family} settings were not written.")
    return state.code


def mounted_rim() -> rl.RimLighting:
    """The lighting entry for the confirmed mounted rim; fails closed for every other state."""
    state = live_state()
    if state is None:
        state = probe_rim()
    rim = rl.for_family(state.family) if state is not None and state.mounted and not state.ambiguous else None
    if rim is None:
        require_rim(RIM.family, state)      # raises with the usual explanation
        return RIM
    if not rim.lighting_editable:
        raise RimMismatch(f"Lighting control needs a capture from the {rim.family} rim; nothing was read or written.")
    return rim


def check_live_profile(report: bytes, rim: rl.RimLighting = RIM, node: tuple[int, int, int] | None = None) -> int:
    """Check the rim code and the profile structure; raise ProfileCheckError when not editable.

    ``node`` is the open hidraw node the report came from; the rim must have been
    observed on that node, not on an earlier connection of the wheel.
    """
    code = _rim_code(rim, node)
    problems = rl.check_profile(report, rim)
    if problems:
        raise ProfileCheckError(problems, report, code, rim)
    return code


def _decoded(report: bytes, rim: rl.RimLighting = RIM) -> bytes:
    return bytes(report[offset] for offset in sorted(rl.decoded_offsets(rim)))


# ---- decoding ----------------------------------------------------------------

def _threshold_ranks(thresholds: tuple[int, ...] | bytes) -> tuple[int, ...]:
    ordered = sorted(set(thresholds))
    return tuple(ordered.index(threshold) for threshold in thresholds)


def _redline_prefix(thresholds: tuple[int, ...], redline: int, enabled: bool) -> int:
    return 1 + sum(value >= redline for value in thresholds) if enabled else 0


def validate_rpm_thresholds(
    snapshot: LightingSnapshot, thresholds: tuple[int, ...], *, redline: int | None = None,
) -> None:
    if (not isinstance(thresholds, tuple) or len(thresholds) != RPM_STAGE_COUNT
            or any(type(threshold) is not int or not 0 <= threshold <= 100 for threshold in thresholds)):
        raise ValueError("Enter nine GTS RPM stage thresholds from 0% to 100%")
    if redline is not None and (type(redline) is not int or not 0 <= redline <= 100):
        raise ValueError("Enter a GTS RPM redline threshold from 0% to 100%")
    if snapshot.rpm_palette_editable:
        if _threshold_ranks(snapshot.rpm_thresholds) != _threshold_ranks(thresholds):
            raise ValueError("Keep the existing order and ties among the nine RPM stages")
        if (snapshot.rpm_redline if redline is None else redline) < max(thresholds):
            raise ValueError("Set the GTS RPM redline at or above the highest stage threshold")
        return
    # Without every LED's colours and row length the redline cells cannot move,
    # so the stages keep their order and ties relative to the redline as well.
    old = snapshot.rpm_thresholds + (snapshot.rpm_redline,)
    new = thresholds + (snapshot.rpm_redline if redline is None else redline,)
    if _threshold_ranks(old) != _threshold_ranks(new):
        raise ValueError("Keep the existing RPM threshold order and ties, including the redline")


def _decode_button(button: str, value: int, family: str = RIM.family) -> ButtonLighting:
    color = next((name for name, code in _COLORS.items() if code == value & _COLOR_MASK), None)
    effect = next((name for name, code in _EFFECTS.items() if code == value & _TRIGGER_MASK), None)
    if color is None or effect is None:
        raise ValueError(f"Unsupported {family} {button} lighting value 0x{value:02x} in the wheel profile")
    return ButtonLighting(color, effect)


def _full_palette(snapshot: LightingSnapshot, normal, redline, enabled: bool, threshold: int) -> RpmPalette:
    rev = decode_matrix(snapshot._report[_matrix(snapshot.rim)])
    seed = snapshot._seed
    widths = seed.widths if seed else rev.widths
    return RpmPalette(tuple(widths), tuple(normal), tuple(redline), enabled, threshold)


def _snapshot(fd: int, profile: WheelProfile, report: bytes, key: str, *, first_run: bool = False,
              changed: tuple[str, ...] = (), backup: Path | None = None, record=None,
              rim: rl.RimLighting = RIM) -> LightingSnapshot:
    buttons = tuple(_decode_button(name, report[offset], rim.family) for name, offset in rim.buttons)
    names = [name for name, _ in rim.buttons]
    b4 = buttons[names.index(primary_button(rim))]
    thresholds = tuple(report[_STAGE_THRESHOLDS])
    redline = report[_REDLINE_THRESHOLD]
    if not rim.rev_columns or "rev_colors" not in rim.editable:
        return LightingSnapshot(
            b4.color, b4.effect, report[rl.BRIGHTNESS], thresholds, redline, True, profile, _node_identity(fd),
            report, buttons=buttons, first_run=first_run, changed_since_last_seen=changed,
            backup=backup, _wheel_key=key, rim=rim,
        )
    matrix = _matrix(rim)
    rev = decode_matrix(report[matrix])
    # Legacy palette journals only ever described the GTS.
    legacy = _legacy_layouts() if rim.key == RIM.key else ()
    seed = _matching_seed(report, chain(_record_layouts(record), legacy), rim)
    normal, redline_colors = rev.normal, rev.redline
    enabled = None if rev.prefix is None else rev.prefix > 0
    if seed is not None:
        normal = tuple(seed.normal[i] if value is None else value for i, value in enumerate(normal))
        redline_colors = tuple(seed.redline[i] if value is None else value for i, value in enumerate(redline_colors))
        enabled = seed.enabled
    widths = seed.widths if seed is not None else rev.widths
    editable = False
    if rev.canonical and enabled is not None and None not in (*widths, *normal, *redline_colors):
        try:
            palette = RpmPalette(tuple(widths), normal, redline_colors, enabled, redline)
            editable = render_matrix(palette, thresholds) == report[matrix]
        except ValueError:
            editable = False
    return LightingSnapshot(
        b4.color, b4.effect, report[rl.BRIGHTNESS], thresholds, redline, True, profile, _node_identity(fd), report,
        rpm_colors=normal, rpm_redline_colors=redline_colors, rpm_redline_enabled=enabled, buttons=buttons,
        rpm_palette_editable=editable, first_run=first_run, changed_since_last_seen=changed,
        backup=backup, _wheel_key=key, _seed=seed, rim=rim,
    )


# ---- public API ----------------------------------------------------------------

_first_run_backups: dict[str, bytes] = {}


def read_lighting(rim: rl.RimLighting | None = None) -> LightingSnapshot:
    """Read, identify and check the profile. A first read of a wheel also saves a raw backup."""
    rim = rim or mounted_rim()
    with reserve_wheel_access():
        migrate_legacy_enrollment()
        profile = _current_profile()
        with _device(profile) as fd:
            _verify_firmware(fd, profile)
            report = _get_stable_profile(fd, profile)
            code = check_live_profile(report, rim, _node_identity(fd))
            key = wheel_key(profile, code)
            record = _load_records().get(key)
            if type(record) is not dict:
                backup = None
                if _first_run_backups.get(key) != report:
                    backup = save_gts_report_backup(backup_directory(), report)
                    _first_run_backups[key] = report
                return _snapshot(fd, profile, report, key, first_run=True, backup=backup, rim=rim)
            snapshot = _snapshot(fd, profile, report, key, changed=_changes_since_last_seen(record, report, rim),
                                 record=record, rim=rim)
            _record_wheel(key, report, rim=rim)
            return snapshot


def confirm_wheel(snapshot: LightingSnapshot) -> LightingSnapshot:
    """Save the per-wheel record after the user confirmed the first-run preview."""
    if not snapshot.first_run:
        return snapshot
    _record_wheel(snapshot._wheel_key, snapshot._report, confirm=True, rim=snapshot.rim)
    return replace(snapshot, first_run=False)


def capture_profile(report: bytes | None = None) -> dict:
    """Raw profile plus decoded fields and check results, for a rim capture export.

    Without ``report`` this reads the wheel once (read-only, no rim requirement
    beyond a mounted rim code being known).
    """
    if report is None:
        with reserve_wheel_access():
            profile = _current_profile()
            with _device(profile) as fd:
                report = _get_stable_profile(fd, profile)
    state = live_state()
    return rl.capture_profile(report, _capture_rim(state), rim_code=state.code if state is not None else None)


def _capture_rim(state) -> rl.RimLighting | None:
    """The lighting table for a capture: only for a single, confirmed rim (never a shared code guess)."""
    if state is None or not state.mounted or state.ambiguous:
        return None
    rim = rl.for_family(state.family)
    return rim if rim is not None and rim.rim_code == state.code else None


def collect_capture(rim_info: dict) -> dict:
    """The rim_capture collector: one read-only profile read, shaped as rim_capture.build_payload expects.

    ``rim_info`` is the description from the Lighting tab (key, model, code, detection_rule).
    """
    try:
        with reserve_wheel_access():
            profile = _current_profile()
            with _device(profile) as fd:
                firmware = unpack_from("<H", _read_status(fd), _FIRMWARE_OFFSET)[0]
                report = _get_stable_profile(fd, profile)
    except (OSError, ValueError, RuntimeError) as error:
        raise rim_capture.CaptureUnavailable(
            f"Could not read the rim profile for a capture. {error or type(error).__name__}") from error
    state = live_state()
    rim = _capture_rim(state)
    if state is None or rim_info.get("code") != state.code:
        raise rim_capture.CaptureUnavailable("The mounted rim changed. Try the capture again.")
    return {
        "base_model": profile.model or "",
        "usb_revision": profile.usb_revision or "",
        "firmware_number": firmware,
        "profile_hex": report.hex(),
        "decoded": rl.capture_fields(report, rim),
        "rim_model": rim_info.get("model", ""),
        "rim_code": state.code,
        "detection_rule": rim_info.get("detection_rule", ""),
    }


def describe_preview(snapshot: LightingSnapshot) -> str:
    """A short plain-text summary of the decoded profile for the first-run confirmation."""
    lines = [f"Brightness: {snapshot.brightness}%"]
    for name, setting in zip(snapshot.button_names, snapshot.buttons or ()):
        lines.append(f"{name}: {setting.color}, {setting.effect}")
    lines.append("RPM thresholds: " + ", ".join(f"{value}%" for value in snapshot.rpm_thresholds)
                 + f"; redline {snapshot.rpm_redline}%")
    if snapshot.backup is not None:
        lines.append(f"Backup saved: {snapshot.backup}")
    return "\n".join(lines)


def _send_profile(fd: int, profile: WheelProfile, report: bytes, rim: rl.RimLighting = RIM) -> None:
    require_rim(rim.family, node=_node_identity(fd))
    # A SET part replaces the GET report ID with a two-byte part header.
    parts = []
    for index in range(_PART_COUNT):
        start = 1 + index * _PART_PAYLOAD
        parts.append(bytes((_PART_ID, index)) + report[start:start + _PART_PAYLOAD])

    for number, part in enumerate(parts * _REPETITIONS):
        if number:
            sleep(_PART_INTERVAL)
        if number % _PART_COUNT == 0:
            _require_same_device(fd, profile)
            _check_simpro_closed()
        data = bytearray(part)
        if ioctl(fd, _SET_PART, data, True) != len(data):
            raise OSError(f"Incomplete {rim.family} lighting write")


class _ReadbackError(OSError):
    pass


def _readback(fd: int, profile: WheelProfile, base: bytes, expected: bytes, rim: rl.RimLighting = RIM) -> bytes:
    """Wait for two equal reads that confirm ``expected`` semantically; return the readback."""
    mismatches = []
    for _ in range(5):
        sleep(0.05)
        first = _get_profile(fd)
        if not _same_profile(_get_profile(fd), first):
            mismatches = ["the profile was still changing"]
            continue
        mismatches = rl.readback_mismatches(rim, base, expected, first)
        if not mismatches:
            _require_same_device(fd, profile)
            return first
    raise _ReadbackError("The wheel did not confirm the lighting change: " + "; ".join(mismatches[:3]))


def _restore(fd: int, profile: WheelProfile, backup: bytes, rim: rl.RimLighting = RIM) -> str:
    try:
        _send_profile(fd, profile, backup, rim)
        _readback(fd, profile, backup, backup, rim)
    except (OSError, ValueError) as error:
        return f"The automatic restore could not be verified ({error})"
    return "The previous lighting was restored and verified"


def apply_color(snapshot: LightingSnapshot, color: str) -> LightingSnapshot:
    if color is None:
        raise ValueError(f"Select a supported {snapshot.rim.family} {primary_button(snapshot.rim)} effect color")
    return apply_lighting(snapshot, color=color)


_COUNT_WORDS = {9: "nine", 15: "fifteen"}


def _colour_changes(name, requested, previous, palette_editable, family=RIM.family):
    """Validate a per-LED colour tuple; None stays None only where the matrix hides the colour."""
    if requested is None:
        return None
    count = len(previous) if previous is not None else RPM_STAGE_COUNT
    message = f"Select {_COUNT_WORDS.get(count, count)} supported {family} RPM colors"
    if not isinstance(requested, tuple) or previous is None or len(requested) != count:
        raise ValueError(message)
    for value, old in zip(requested, previous):
        if value is None and old is None:
            continue
        if type(value) is not int or not 1 <= value <= len(COLOR_CHOICES):
            raise ValueError(message)
        if value != old and old is None and not palette_editable:
            raise ValueError(f"The wheel's RPM matrix does not show that {name} color, so it cannot be changed")
    return requested


def apply_lighting(
    snapshot: LightingSnapshot, *, color: str | None = None, effect: str | None = None,
    brightness: int | None = None, rpm_thresholds: tuple[int, ...] | None = None,
    rpm_colors: tuple[int | None, ...] | None = None, rpm_redline_colors: tuple[int | None, ...] | None = None,
    rpm_redline_enabled: bool | None = None, rpm_redline_threshold: int | None = None,
    buttons: dict[str, ButtonLighting] | None = None,
) -> LightingSnapshot:
    rim = snapshot.rim
    family = rim.family
    primary = primary_button(rim)
    if snapshot.first_run:
        raise ValueError("Confirm the lighting preview for this wheel before the first change")
    if not rim.lighting_editable:
        raise ValueError(f"Lighting control needs a capture from the {family} rim")
    if color is not None and (not isinstance(color, str) or color not in _COLORS):
        raise ValueError(f"Select a supported {family} {primary} effect color")
    if effect is not None and (not isinstance(effect, str) or effect not in _EFFECTS):
        raise ValueError(f"Select a supported {family} {primary} lighting effect assignment")
    button_changes = {}
    previous_buttons = dict(zip(snapshot.button_names, snapshot.buttons or ()))
    if buttons is not None:
        if not isinstance(buttons, dict):
            raise ValueError(f"Select a supported color and lighting effect for each {family} button")
        if primary in buttons and (color is not None or effect is not None):
            raise ValueError(f"Provide one setting per {family} button")
        for button, setting in buttons.items():
            if (button not in previous_buttons or not isinstance(setting, ButtonLighting)
                    or not isinstance(setting.color, str) or setting.color not in _COLORS
                    or not isinstance(setting.effect, str) or setting.effect not in _EFFECTS):
                raise ValueError(f"Select a supported color and lighting effect for each {family} button")
            if setting != previous_buttons[button]:
                button_changes[button] = setting
    if color is not None or effect is not None:
        b4 = previous_buttons.get(primary, ButtonLighting(snapshot.color, snapshot.effect))
        setting = ButtonLighting(color or b4.color, effect or b4.effect)
        if setting != b4:
            button_changes[primary] = setting
    for button, setting in button_changes.items():
        if button in rim.colour_only and setting.effect != previous_buttons[button].effect:
            raise ValueError(f"The {family} {button} effect is kept as read; only its colour can change")
    if brightness is not None and (type(brightness) is not int or not 0 <= brightness <= 100):
        raise ValueError(f"Enter a {family} lighting brightness from 0% to 100%")
    if rpm_redline_enabled is not None and type(rpm_redline_enabled) is not bool:
        raise ValueError(f"Set whether the {family} RPM redline is enabled")
    if rpm_redline_threshold is not None and (
        type(rpm_redline_threshold) is not int or not 0 <= rpm_redline_threshold <= 100
    ):
        raise ValueError(f"Enter a {family} RPM redline threshold from 0% to 100%")
    requested = {
        "buttons": bool(button_changes),
        "brightness": brightness is not None and brightness != snapshot.brightness,
        "thresholds": rpm_thresholds is not None and rpm_thresholds != snapshot.rpm_thresholds,
        "redline": (rpm_redline_threshold is not None and rpm_redline_threshold != snapshot.rpm_redline)
                   or (rpm_redline_enabled is not None and rpm_redline_enabled != snapshot.rpm_redline_enabled),
        "rev_colors": (rpm_colors is not None and rpm_colors != snapshot.rpm_colors)
                      or (rpm_redline_colors is not None and rpm_redline_colors != snapshot.rpm_redline_colors),
    }
    blocked = sorted(name for name, wanted in requested.items() if wanted and name not in rim.editable)
    if blocked:
        raise ValueError(f"{family} lighting does not allow changing: {', '.join(blocked)}")
    editable = snapshot.rpm_palette_editable
    normal = _colour_changes("normal", rpm_colors, snapshot.rpm_colors, editable, family) or snapshot.rpm_colors
    redline_colors = (_colour_changes("redline", rpm_redline_colors, snapshot.rpm_redline_colors, editable, family)
                      or snapshot.rpm_redline_colors)
    thresholds = snapshot.rpm_thresholds if rpm_thresholds is None else rpm_thresholds
    redline = snapshot.rpm_redline if rpm_redline_threshold is None else rpm_redline_threshold
    if rpm_thresholds is not None or rpm_redline_threshold is not None:
        validate_rpm_thresholds(snapshot, thresholds, redline=rpm_redline_threshold)
    enabled = snapshot.rpm_redline_enabled if rpm_redline_enabled is None else rpm_redline_enabled
    if enabled is None and rpm_redline_enabled is not None:
        raise ValueError("The wheel's RPM matrix layout is not recognized, so the redline cannot be switched")
    matrix = _matrix(rim)
    if rim.rev_columns and "rev_colors" in rim.editable:
        rev = decode_matrix(snapshot._report[matrix])
        # The wheel's own layout is whatever it reads back (it may rewrite thresholds without
        # re-rendering the matrix), so only a requested change of the redline switch or of
        # the redline cell count counts as a layout change.
        layout_changes = (enabled != snapshot.rpm_redline_enabled
                          or (enabled is not None and rev.prefix is not None
                              and _redline_prefix(thresholds, redline, enabled)
                              != _redline_prefix(snapshot.rpm_thresholds, snapshot.rpm_redline, enabled)))
    else:
        layout_changes = False
    if layout_changes and not editable:
        raise ValueError("The redline layout cannot change because the wheel's RPM matrix does not show "
                         "every LED's colours and row length")
    # Untested rims: the per-serial, per-rim "not physically tested" acknowledgement comes first.
    settings_gate.require_lighting_ack(rim.key, getattr(snapshot._profile, "usb_serial", None), tested=rim.tested)

    with reserve_wheel_access():
        profile = _current_profile()
        stale = f"The selected wheel or {family} lighting profile changed. Read {family} lighting again"
        if profile != snapshot._profile:
            raise ValueError(stale)
        with _device(profile, write=True) as fd:
            if _node_identity(fd) != snapshot._node_identity:
                raise ValueError(stale)
            _verify_firmware(fd, profile)
            fresh = _get_stable_profile(fd, profile)
            code = check_live_profile(fresh, rim, _node_identity(fd))
            key = wheel_key(profile, code)
            if key != snapshot._wheel_key or _decoded(fresh, rim) != _decoded(snapshot._report, rim):
                raise ValueError(stale)

            # Read-modify-write: start from the fresh read and change decoded fields only.
            updated = bytearray(fresh)
            offsets = rim.button_offsets
            for button, setting in button_changes.items():
                updated[offsets[button]] = _COLORS[setting.color] | _EFFECTS[setting.effect]
            if brightness is not None:
                updated[rl.BRIGHTNESS] = brightness   # byte 234 stays as read
            updated[_STAGE_THRESHOLDS] = bytes(thresholds)
            updated[_REDLINE_THRESHOLD] = redline
            colour_edit = normal != snapshot.rpm_colors or redline_colors != snapshot.rpm_redline_colors
            palette = _full_palette(snapshot, normal, redline_colors, enabled, redline) if editable else None
            if layout_changes or (colour_edit and editable):
                updated[matrix] = render_matrix(palette, thresholds)
            elif colour_edit:
                updated[matrix] = recolor_matrix(
                    fresh[matrix],
                    tuple(new if new != old else None for new, old in zip(normal, snapshot.rpm_colors)),
                    tuple(new if new != old else None for new, old in zip(redline_colors, snapshot.rpm_redline_colors)),
                )
            expected = bytes(updated)
            decoded = rl.decoded_offsets(rim)
            if any(expected[i] != fresh[i] for i in range(_PROFILE_SIZE) if i not in decoded):
                raise ValueError("Internal error: an edit touched a byte outside the decoded fields")
            problems = rl.check_profile(expected, rim)
            if problems:
                raise ValueError(f"The requested lighting is not valid: {problems[0]}")
            if expected == fresh:
                if palette is not None and colour_edit:
                    # Only colours the matrix does not show changed: keep them for the editor.
                    _record_wheel(key, fresh, layout=palette, rim=rim)
                    return _snapshot(fd, profile, fresh, key, record=_load_records().get(key), rim=rim)
                return snapshot

            _check_simpro_closed()
            directory = backup_directory()
            try:
                backup = save_gts_report_backup(directory, fresh)
            except OSError as error:
                raise OSError(f"Could not save a {family} lighting backup in {directory}. "
                              f"The apply was canceled. {error}") from error
            if not _same_profile(_get_stable_profile(fd, profile), fresh):
                raise ValueError(f"The {family} lighting profile changed while saving the backup. Nothing was written. "
                                 f"Backup: {backup}")
            try:
                _send_profile(fd, profile, expected, rim)
                readback = _readback(fd, profile, fresh, expected, rim)
            except _ReadbackError as error:
                raise OSError(f"{error}. {_restore(fd, profile, fresh, rim)}. "
                              f"Before-change {family} lighting backup: {backup}. "
                              "Read GTS lighting again before retrying") from error
            except (OSError, ValueError) as error:
                raise OSError(f"{error}. Before-change {family} lighting backup: {backup}. "
                              "Read GTS lighting again before retrying") from error
            _record_wheel(key, readback, layout=palette, rim=rim)
            return _snapshot(fd, profile, readback, key, record=_load_records().get(key), rim=rim)
