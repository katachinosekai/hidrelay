"""Send live RPM and button lighting to a GTS wheel over hidraw, behind the lighting profile checks."""

from contextlib import contextmanager, suppress
from fcntl import ioctl
from threading import Event
from time import monotonic, sleep
from typing import Iterable

from alpha_profile import WheelProfile
from bridge_state import RuntimeLockBusy, reserve_runtime_lock
import gts_lighting as lighting
from wheelbase_settings import _current_profile, _device, _require_same_device, _same_node


_WRITE_INTERVAL = 0.025
_PROFILE_INTERVAL = 0.25
_STALE_INTERVAL = 0.4
_THRESHOLDS = slice(41, 51)
_IDLE_REPORT = bytes.fromhex("91 04 00 00 00 a0 10 00 00 64") + bytes(52)
# Byte 5 low nibble and the byte 16 flag codes. ABS and TC are captured;
# Pit Limiter, DRS and the flag codes come from offline protocol evidence and
# are not yet verified on a physical GTS.
_BUTTON_BITS = {"ABS": 0x01, "Traction Control": 0x02, "Pit Limiter": 0x04, "DRS": 0x08}
FLAGS = ("green", "blue", "yellow", "black", "white")
_FLAG_CODES = {name: code for code, name in enumerate(FLAGS, 1)}


@contextmanager
def _reserve_rpm_output():
    # The bridge already holds bridge.lock against persistent settings changes.
    # A separate lock prevents two launchers sharing a bridge from writing RPM.
    try:
        with reserve_runtime_lock("gts-rpm.lock"):
            yield
    except RuntimeLockBusy as error:
        raise OSError("Another launcher already owns the GTS RPM lights") from error


def _rpm_report(sample, thresholds):
    if sample is None:
        return _IDLE_REPORT
    # (rpm, redline), (rpm, redline, events) or (rpm, redline, events, flag).
    rpm, redline = sample[:2]
    events = sample[2] if len(sample) >= 3 else ()
    flag = _FLAG_CODES.get(sample[3], 0) if len(sample) >= 4 else 0
    # The event bits share byte 5 with the RPM stage in the high nibble.
    button_bits = sum(bit for name, bit in _BUTTON_BITS.items() if name in events)
    rpm_known = type(rpm) is int and rpm > 0 and type(redline) is int and redline > 0
    if not rpm_known and not button_bits and not flag:
        return _IDLE_REPORT
    report = bytearray(_IDLE_REPORT)
    if rpm_known:
        fraction = min(100, 100 * rpm // redline)
        stage = len(thresholds) - sum(threshold <= fraction for threshold in thresholds)
        report[3:5] = min(rpm, 0x7FFF).to_bytes(2, "big")
        report[5] = stage << 4
        report[14] = fraction
    report[5] |= button_bits
    # This live marker was set in every captured in-game telemetry report.
    # Offline evidence instead reads byte 15 as completed laps; kept at 0x01.
    report[15] = 0x01
    report[16] = flag
    return bytes(report)


def _send(fd, report):
    lighting.require_rim("GTS", node=lighting._node_identity(fd))
    data = bytearray(report)
    if ioctl(fd, lighting._SET_PART, data, True) != len(data):
        raise OSError("Incomplete GTS RPM lighting report")


def _check_profile(fd, baseline):
    # Decoded fields must stay as read; opaque bytes only within the wheel's documented clean-up.
    current = lighting._get_profile(fd)
    if lighting.rl.readback_mismatches(lighting.RIM, baseline, baseline, current):
        raise ValueError("The GTS lighting profile changed during RPM output")


def _check_write(fd, profile):
    if profile.usb_path.stat().st_ino != profile.usb_inode or not _same_node(fd, profile.raw_path):
        raise ValueError("The selected wheelbase changed during GTS RPM output")
    lighting._check_simpro_closed()


def run_rpm_lights(
    profile: WheelProfile,
    samples: Iterable[tuple[int, int] | tuple[int, int | None, frozenset[str]]
                      | tuple[int, int | None, frozenset[str], str | None] | None],
    stop: Event,
) -> None:
    """Consume RPM, optional button activity and an optional flag name (FLAGS) while the launcher owns the bridge."""
    if stop.is_set():
        return
    with _reserve_rpm_output():
        if _current_profile() != profile:
            raise ValueError("The selected wheelbase changed before GTS RPM output")
        with _device(profile, write=True) as fd:
            lighting._verify_firmware(fd, profile)
            baseline = lighting._get_stable_profile(fd, profile)
            # Rim code plus the same structural check as profile edits. The live
            # frames never change the stored profile, so no first-run record is needed.
            lighting.check_live_profile(baseline, node=lighting._node_identity(fd))
            thresholds = baseline[_THRESHOLDS]
            if any(threshold > 100 for threshold in thresholds):
                raise ValueError("Unsupported GTS RPM lighting thresholds")
            lighting._check_simpro_closed()

            next_write = 0.0
            next_profile_check = 0.0
            last_sample_at = 0.0
            is_idle = True
            attempted = False
            try:
                for sample in samples:
                    if stop.is_set():
                        break
                    now = monotonic()
                    if sample is not None:
                        last_sample_at = now
                    elif now - last_sample_at < _STALE_INTERVAL:
                        continue
                    if now < next_write:
                        continue
                    report = _rpm_report(sample, thresholds)
                    if report == _IDLE_REPORT and is_idle:
                        continue
                    # Check live ownership on every write. Read the full HID
                    # profile periodically to keep control traffic low.
                    if now >= next_profile_check:
                        _require_same_device(fd, profile)
                        _check_profile(fd, baseline)
                        next_profile_check = monotonic() + _PROFILE_INTERVAL
                    _check_write(fd, profile)
                    if stop.is_set():
                        break
                    attempted = True
                    try:
                        _send(fd, report)
                        is_idle = report == _IDLE_REPORT
                    finally:
                        next_write = monotonic() + _WRITE_INTERVAL
            finally:
                if attempted:
                    # Use the same device and profile guards during cleanup.
                    with suppress(OSError, ValueError):
                        remaining = next_write - monotonic()
                        if remaining > 0:
                            sleep(remaining)
                        _require_same_device(fd, profile)
                        _check_profile(fd, baseline)
                        _check_write(fd, profile)
                        _send(fd, _IDLE_REPORT)
