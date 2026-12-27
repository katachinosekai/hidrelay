"""Read and apply supported SIMAGIC Alpha Ultimate settings over Linux hidraw.

Wire-format reference: JacKeTUs/simagic-ff (GPL-2.0), commit 6fa8c4bc,
hid-simagic-settings.c/.h and hid-simagic-sysfs.c. This module implements
the feature-report layout using Python's Linux hidraw interface.
https://github.com/JacKeTUs/simagic-ff/tree/6fa8c4bc6e9ad09e3913630978f742785fdf6428
"""

from contextlib import contextmanager
from dataclasses import dataclass
from fcntl import ioctl
import os
import stat
from struct import pack_into, unpack, unpack_from
from time import sleep

from evdev import _input, ecodes

from alpha_profile import HID_USB_ALPHA, WheelProfile, canonical_model, select_wheel
from bridge_state import reserve_wheel_access
from device_registry import BASES_BY_KEY, alpha_family_for_firmware
from settings_gate import (
    SettingsAccess, check_writable, clamp_changes, require_critical_confirmation, settings_access,
)
from motor import HIDIOCGFEATURE_64, HIDIOCGRAWINFO


SETTINGS = {
    "max_angle": ("Maximum steering angle", 90, 2520, "°"),
    "ff_strength": ("Force feedback strength", -100, 100, "%"),
    "max_torque": ("Max Torque", 0, 100, "%"),
    "smoothness": ("Smoothness", 0, 10, ""),
    "feedback_frequency": ("Feedback Frequency", 0, 9, ""),
    "wheel_rotation_speed": ("Wheel rotation speed", 0, 100, "%"),
    "mechanical_centering": ("Mechanical spring", 0, 100, "%"),
    "mechanical_damper": ("Mechanical damping", 0, 100, "%"),
    "center_damper": ("Center damping", 0, 100, "%"),
    "mechanical_friction": ("Mechanical friction", 0, 100, "%"),
    "game_centering": ("Game spring", 0, 200, "%"),
    "game_inertia": ("Game inertia", 0, 200, "%"),
    "game_damper": ("Game damping", 0, 200, "%"),
    "game_friction": ("Game friction", 0, 200, "%"),
    "angle_lock": ("Steering lock angle", 90, 2520, "°"),
    "feedback_detail": ("Feedback detail", 0, 100, "%"),
    "angle_lock_strength": ("Steering lock strength", 0, 2, ""),
    "mechanical_inertia": ("Mechanical inertia", 0, 100, "%"),
    "filter_level": ("Filter level", 0, 20, ""),
}

_FIELDS = {
    "max_angle": (2, "<H"),
    "ff_strength": (4, "<h"),
    "smoothness": (6, "B"),
    "wheel_rotation_speed": (7, "B"),
    "mechanical_centering": (8, "B"),
    "mechanical_damper": (9, "B"),
    "center_damper": (10, "B"),
    "mechanical_friction": (11, "B"),
    "game_centering": (12, "B"),
    "game_inertia": (13, "B"),
    "game_damper": (14, "B"),
    "game_friction": (15, "B"),
    "angle_lock": (16, "<H"),
    "feedback_detail": (18, "B"),
    "feedback_frequency": (19, "B"),
    "angle_lock_strength": (20, "B"),
    "mechanical_inertia": (22, "B"),
    "max_torque": (23, "B"),
    "filter_level": (50, "B"),
}
_LEGACY_FIELDS = ("max_angle", "ff_strength", "mechanical_damper")
# Each command copies its full live status range to preserve unrelated bytes.
# Group 4 (filter level) is the 80 04 frame confirmed on an Alpha Ultimate v195:
# frame bytes 2..15 mirror status bytes 46..59, except that frame byte 2 is
# always 0 and frame byte 13 carries only the low nibble of status byte 57.
# The wireless channel (55) and the rest of 57 are thereby sent back unchanged.
# The older 80 10 39 00 07 layout is ignored by the Alpha and is not used:
# every base HIDRelay writes is an Alpha-protocol base (settings_gate keeps
# other protocols read-only).
_GROUPS = {
    1: (b"\x80\x01", slice(2, 16)),
    2: (b"\x80\x02", slice(16, 24)),
    4: (b"\x80\x04", slice(46, 60)),
}
_FILTER_GROUP_ZERO_OFFSET = 46
_FILTER_GROUP_NIBBLE_OFFSET = 57
# Readback and the pre-write consistency check compare these status bytes,
# including everything the filter frame mirrors (46..59).
_VERIFIED_STATUS_RANGES = (slice(0, 24), slice(46, 60))
_STATUS_ID = 0x81
_REPORT_LENGTH = 64
_WHEEL_CHANNEL_OFFSET = 55
_FIRMWARE_OFFSET = 58
_HIDIOCSFEATURE_64 = 0xC0404806
_OPEN_FLAGS = os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOFOLLOW


@dataclass(frozen=True)
class WheelbaseSettings:
    model: str
    firmware: str
    values: dict[str, int]
    identity: WheelProfile
    _firmware_number: int
    wheel_channel: int | None = None
    writable: bool = True
    verified_firmware: bool = True
    access: SettingsAccess | None = None

    @property
    def writable_fields(self) -> frozenset:
        if not self.writable:
            return frozenset()
        if self.access is None:
            return frozenset(self.values)
        return self.access.writable & frozenset(self.values)

    @property
    def tested(self) -> bool:
        return self.access is None or self.access.tested

    @property
    def firmware_model(self):
        return model_from_version_word(self._firmware_number)


def model_from_version_word(word):
    """Return the model name for a status version word, or None when unknown.

    The bands live in device_registry.ALPHA_FIRMWARE_BANDS.
    """
    key = alpha_family_for_firmware(word)
    return BASES_BY_KEY[key].name if key else None


def _current_profile() -> WheelProfile:
    profile = select_wheel()
    if profile.output_matches and profile.raw_path is not None:
        if profile.verified:
            return profile
        # Untested Alpha-series bases: read known fields; writes follow settings_gate.
        if settings_access(profile.family_key, profile.usb_serial).visible:
            return profile
    raise ValueError("Wheelbase settings require a recognized SIMAGIC Alpha-series base with the "
                     "validated USB layout in normal USB mode")


def _same_node(fd, path):
    opened = os.fstat(fd)
    current = path.lstat()
    return stat.S_ISCHR(opened.st_mode) and (opened.st_dev, opened.st_ino, opened.st_rdev) == (
        current.st_dev, current.st_ino, current.st_rdev
    )


def _require_same_device(fd, profile):
    if _current_profile() != profile or not _same_node(fd, profile.raw_path):
        raise ValueError("The selected wheelbase changed. Read wheelbase settings again")


def _matches_settings_layout(profile):
    return profile.verified and profile.output_matches and profile.usb_revision == "0210"


def _supports_writes(profile, firmware):
    return _matches_settings_layout(profile) and firmware == 18195


@contextmanager
def _device(profile, *, write=False):
    mode = os.O_RDWR if write else os.O_RDONLY
    fd = os.open(profile.raw_path, mode | _OPEN_FLAGS)
    try:
        if unpack("=Ihh", ioctl(fd, HIDIOCGRAWINFO, bytes(8))) != HID_USB_ALPHA:
            raise ValueError("Raw HID device does not match the selected Alpha Ultimate")
        _require_same_device(fd, profile)
        yield fd
    finally:
        os.close(fd)


def _validate(name, value):
    if name not in SETTINGS:
        raise ValueError(f"Unsupported wheelbase setting: {name}")
    label, lower, upper, unit = SETTINGS[name]
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{label} must be an integer from {lower}{unit} to {upper}{unit}")


def _read_status(fd):
    status = bytearray(_REPORT_LENGTH)
    status[0] = _STATUS_ID
    if ioctl(fd, HIDIOCGFEATURE_64, status, True) != len(status) or status[:2] != b"\x81\x06":
        raise OSError("Unexpected Alpha Ultimate status report")
    return status


def _decode_settings(status, field_names):
    values = {}
    for name in field_names:
        offset, fmt = _FIELDS[name]
        value = unpack_from(fmt, status, offset)[0]
        try:
            _validate(name, value)
        except ValueError as error:
            raise ValueError(f"The wheelbase reported unsupported values. {error}") from error
        values[name] = value
    return values


def _untested_snapshot(profile, status, firmware):
    if alpha_family_for_firmware(firmware) != profile.family_key:
        raise ValueError(f"The firmware reports a different model than the {profile.model} USB name. "
                         "Settings stay hidden")
    access = settings_access(profile.family_key, profile.usb_serial)
    values = _decode_settings(status, [name for name in _FIELDS if name in access.visible])
    return WheelbaseSettings(profile.model, f"v{firmware % 1000}", values, profile, firmware,
                             wheel_channel=status[_WHEEL_CHANNEL_OFFSET], writable=bool(access.writable),
                             verified_firmware=False, access=access)


def _snapshot(profile, status):
    firmware = unpack_from("<H", status, _FIRMWARE_OFFSET)[0]
    if firmware in (0, 0xFFFF) or firmware % 1000 == 0:
        raise ValueError(f"{profile.model} reported an invalid firmware version")
    if not profile.verified:
        return _untested_snapshot(profile, status, firmware)
    writable = _matches_settings_layout(profile)
    verified = _supports_writes(profile, firmware)
    if writable and not verified:
        try:
            values = _decode_settings(status, _FIELDS)
        except ValueError:
            writable = False
            values = _decode_settings(status, _LEGACY_FIELDS)
    else:
        values = _decode_settings(status, _FIELDS if writable else _LEGACY_FIELDS)
    wheel_channel = status[_WHEEL_CHANNEL_OFFSET] if writable else None
    # The upstream fw_version attribute uses the last three decimal digits.
    return WheelbaseSettings(profile.model, f"v{firmware % 1000}", values, profile, firmware,
                             wheel_channel=wheel_channel, writable=writable,
                             verified_firmware=verified)


def read_settings() -> WheelbaseSettings:
    with reserve_wheel_access():
        profile = _current_profile()
        with _device(profile) as fd:
            settings = _snapshot(profile, _read_status(fd))
            _require_same_device(fd, profile)
    return settings


def _check_rotation(profile, old_angle, angle):
    fd = os.open(profile.event_path, os.O_RDONLY | _OPEN_FLAGS)
    try:
        device = _input.ioctl_devinfo(fd)
        if (device[:3] != HID_USB_ALPHA or canonical_model(device[4]) != profile.model
                or not _same_node(fd, profile.event_path)):
            raise ValueError("The selected wheelbase steering axis changed")
        value, minimum, maximum, *_ = _input.ioctl_EVIOCGABS(fd, ecodes.ABS_X)
    finally:
        os.close(fd)
    span = maximum - minimum
    if span <= 0 or not minimum <= value <= maximum:
        raise ValueError("The wheelbase reported an invalid steering position")
    offset = abs(value - (minimum + maximum) / 2) / span
    # Require the wheel to be within 2% of the axis midpoint and well inside
    # the proposed travel. The latter also covers large reductions in angle.
    if offset > 0.02 or offset * old_angle > angle / 4:
        raise ValueError("Center the steering wheel before changing its steering angles")


def _group_report(group, source):
    """The 64-byte feature report that writes ``source``'s bytes for ``group``."""
    header, body = _GROUPS[group]
    data = bytearray(source[body])
    if group == 4:
        data[_FILTER_GROUP_ZERO_OFFSET - body.start] = 0
        data[_FILTER_GROUP_NIBBLE_OFFSET - body.start] &= 0x0F
    report = bytearray(_REPORT_LENGTH)
    payload = header + data
    report[:len(payload)] = payload
    return report


def _settings_payload(group, status, changes):
    expected = status.copy()
    for name, value in changes.items():
        offset, fmt = _FIELDS[name]
        pack_into(fmt, expected, offset, value)
    return _group_report(group, expected), expected


def _readback(fd, profile, expected):
    for attempt in range(5):
        if attempt:
            sleep(0.05)
        _require_same_device(fd, profile)
        status = _read_status(fd)
        if all(status[region] == expected[region] for region in _VERIFIED_STATUS_RANGES):
            _require_same_device(fd, profile)
            return status
    raise OSError("The wheelbase did not confirm the requested settings and preservation of related settings")


def _auto_restore(fd, profile, original, sent):
    """Put back every sent group whose live bytes differ from the pre-write status."""
    try:
        for group in reversed(sent):
            _, body = _GROUPS[group]
            _require_same_device(fd, profile)
            status = _read_status(fd)
            if status[body] == original[body]:
                continue
            expected = status.copy()
            expected[body] = original[body]
            report = _group_report(group, original)
            _require_same_device(fd, profile)
            if ioctl(fd, _HIDIOCSFEATURE_64, report, True) != len(report):
                raise OSError("Incomplete restore request")
            _readback(fd, profile, expected)
    except (OSError, ValueError) as error:
        return f" Automatic restore failed: {error}. Use Restore from backup"
    return " The previous settings were restored automatically and read back"


def restore_backup(snapshot: WheelbaseSettings, name: str | None = None, *,
                   confirm_critical: bool = False) -> WheelbaseSettings:
    """One-click restore of the newest (or named) backup, limited to writable fields."""
    from wheelbase_backups import list_backups, load_backup

    if name is None:
        names = list_backups(snapshot)
        if not names:
            raise ValueError("No saved backups match this wheelbase and firmware")
        name = names[0]
    values = load_backup(snapshot, name)
    changes = {key: value for key, value in values.items()
               if key in snapshot.writable_fields and snapshot.values.get(key) != value}
    return apply_settings(snapshot, changes, confirm_critical=confirm_critical)


def apply_settings(snapshot: WheelbaseSettings, changes: dict[str, int], *,
                   confirm_critical: bool = False) -> WheelbaseSettings:
    """Apply changes. Untested models need ``confirm_critical`` for critical-field changes."""
    from wheelbase_backups import backup_label, save_backup

    changes = dict(changes)
    untested = not snapshot.identity.verified
    if untested:
        changes, _ = clamp_changes(changes, SETTINGS)
        # Refuse before opening the device for writing; re-checked against live state below.
        requested = {name: value for name, value in changes.items() if snapshot.values.get(name) != value}
        check_writable(snapshot.access or settings_access(None, None), requested)
        require_critical_confirmation(snapshot.access, requested, snapshot.values, confirm_critical)
    for name, value in changes.items():
        _validate(name, value)

    with reserve_wheel_access():
        profile = _current_profile()
        if profile != snapshot.identity:
            raise ValueError("The selected wheelbase changed. Read wheelbase settings again")
        with _device(profile, write=bool(changes)) as fd:
            status = _read_status(fd)
            current = _snapshot(profile, status)
            _require_same_device(fd, profile)
            differing = {name: value for name, value in changes.items() if current.values.get(name) != value}
            if untested and differing:
                check_writable(current.access, differing)
                require_critical_confirmation(current.access, differing, current.values, confirm_critical)
            if not current.writable and differing:
                raise ValueError("This Alpha Ultimate settings report is supported for readback only")
            if (current._firmware_number != snapshot._firmware_number or current.values != snapshot.values
                    or current.writable != snapshot.writable):
                raise ValueError("Wheelbase settings changed. Read wheelbase settings again")
            changes = {name: value for name, value in changes.items() if current.values[name] != value}
            if not changes:
                return current
            old_angle = current.values["max_angle"]
            old_lock = current.values["angle_lock"]
            angle = changes.get("max_angle", old_angle)
            lock = changes.get("angle_lock", old_lock)
            if old_lock > old_angle:
                raise ValueError("The current steering lock exceeds the current maximum steering angle")
            if lock > angle:
                raise ValueError(f"Maximum steering angle must be at least the steering lock ({lock}°)")
            changing_travel = "max_angle" in changes or "angle_lock" in changes
            if changing_travel:
                _check_rotation(profile, old_angle, lock)
            try:
                backup = save_backup(current)
            except (OSError, ValueError) as error:
                raise OSError(f"Backup failed. The apply was canceled. {error}") from error
            fresh_status = _read_status(fd)
            _require_same_device(fd, profile)
            if any(fresh_status[region] != status[region] for region in _VERIFIED_STATUS_RANGES):
                raise ValueError("Wheelbase settings changed while saving the backup. Refresh before applying")
            status = fresh_status
            # Lower the existing lock first when it would exceed the new maximum.
            # Otherwise the maximum can go first, including when raising both.
            groups = (2, 1, 4) if angle < old_lock else (1, 2, 4)
            confirmed = False
            original = status.copy()
            sent = []
            try:
                for group in groups:
                    _, body = _GROUPS[group]
                    group_changes = {name: value for name, value in changes.items()
                                     if body.start <= _FIELDS[name][0] < body.stop}
                    if not group_changes:
                        continue
                    if confirmed and ("max_angle" in group_changes or "angle_lock" in group_changes):
                        current_angle = unpack_from("<H", status, _FIELDS["max_angle"][0])[0]
                        _check_rotation(profile, current_angle, lock)
                    report, expected = _settings_payload(group, status, group_changes)
                    _require_same_device(fd, profile)
                    sent.append(group)
                    if ioctl(fd, _HIDIOCSFEATURE_64, report, True) != len(report):
                        raise OSError(f"Incomplete {profile.model} settings request")
                    status = _readback(fd, profile, expected)
                    confirmed = True
            except (OSError, ValueError) as error:
                prefix = "Some changes were confirmed before the operation stopped. " if confirmed else ""
                # The tested model keeps its single-report failure behavior; untested
                # models restore what was sent before reporting the failure.
                restored = _auto_restore(fd, profile, original, sent) if untested and sent else ""
                raise OSError(f"{prefix}{error}.{restored}. Before-change backup: {backup_label(backup)}. "
                              "Refresh to read the current settings before retrying") from error
            return _snapshot(profile, status)
