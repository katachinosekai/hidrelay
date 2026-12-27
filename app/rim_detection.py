"""Detect the mounted rim from base input reports and guard rim-specific writes.

Everything here is read-only: it parses input report 01 and keeps small
private records of what the user confirmed. It never opens a device itself.
"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from app_dirs import config_dir, state_dir
import device_registry as registry

REPORT_ID = 1
MIN_REPORT = 32          # byte 31 is the highest byte read
# Rim codes, names and the selector location come from device_registry.
RIM_BYTE = registry.RIM_SELECTOR_OFFSET
RIM_MASK = registry.RIM_SELECTOR_MASK
BUTTON_START_BIT = 100   # base button code 1 is bit 4 of byte 12
BUTTON_COUNT = 116
SHARED_CODE = registry.RIMS_BY_KEY["gt1"].selector   # GT1 and GT4 share one rim code
# Labelled confirmation presses for a shared rim code: base button -> rim name.
CONFIRMATION_PRESSES = {SHARED_CODE: {2: registry.RIMS_BY_KEY["gt1"].name,
                                      7: registry.RIMS_BY_KEY["gt4"].name}}
SHARED_LABEL = "/".join(rim.name for rim in registry.identify_rim_selector(SHARED_CODE).candidates)


def unrecognized_name(code: int) -> str:
    return f"{registry.UNRECOGNIZED} (rim code {code})"


@dataclass(frozen=True)
class InputFrame:
    rim_code: int
    buttons: frozenset


def parse_report(report) -> InputFrame:
    report = bytes(report)
    if report[:1] != bytes((REPORT_ID,)) or len(report) < MIN_REPORT:
        raise ValueError("Expected a complete input report 01")
    pressed = set()
    for code in range(1, BUTTON_COUNT + 1):
        byte, bit = divmod(BUTTON_START_BIT + code - 1, 8)
        if byte < len(report) and report[byte] >> bit & 1:
            pressed.add(code)
    return InputFrame(report[RIM_BYTE] & RIM_MASK, frozenset(pressed))


@dataclass(frozen=True)
class RimState:
    code: int                     # 0 means no rim mounted
    name: str                     # shown to the user
    confirmed: bool = False       # shared codes only
    family: str | None = None     # resolved name, or None while ambiguous

    @property
    def mounted(self):
        return self.code != 0

    @property
    def ambiguous(self):
        return self.code in CONFIRMATION_PRESSES and not self.confirmed


NO_RIM = RimState(0, "No rim")


def describe(code: int, confirmed: str | None = None) -> RimState:
    match = registry.identify_rim_selector(code)
    if not match.mounted:
        return NO_RIM
    if code in CONFIRMATION_PRESSES:
        if confirmed in CONFIRMATION_PRESSES[code].values():
            return RimState(code, confirmed, True, confirmed)
        return RimState(code, SHARED_LABEL, False, None)
    if match.recognized:
        return RimState(code, match.name, True, match.name)
    return RimState(code, unrecognized_name(code), False, None)


def _private_write(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, prefix=path.name, delete=False, encoding="utf-8") as tmp:
        os.fchmod(tmp.fileno(), 0o600)
        json.dump(data, tmp, indent=2, sort_keys=True)
    os.replace(tmp.name, path)


def _private_read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def confirmations_path() -> Path:
    return config_dir() / "rim-confirmations.json"


class RimTracker:
    """Follow input reports from one base, resolving shared rims by labelled presses."""

    def __init__(self, serial: str | None, path: Path | None = None):
        self.serial = serial
        self.path = path or confirmations_path()
        self.state = NO_RIM
        self._previous = frozenset()
        self._seen = False
        self.buttons = frozenset()

    def _stored(self):
        entry = _private_read(self.path).get(self.serial) if self.serial else None
        return entry if isinstance(entry, dict) else {}

    def _store(self, entry):
        if not self.serial:
            return
        data = _private_read(self.path)
        if entry is None:
            if self.serial not in data:
                return
            del data[self.serial]
        else:
            data[self.serial] = entry
        _private_write(self.path, data)

    def forget(self):
        self._store(None)
        self.state = describe(self.state.code)

    def feed(self, report) -> RimState:
        frame = parse_report(report)
        stored = self._stored()
        if stored and stored.get("code") != frame.rim_code:
            self._store(None)           # a different rim (or none) resets the confirmation
            stored = {}
        if frame.rim_code in CONFIRMATION_PRESSES and not stored:
            # Only an isolated new press counts: exactly one button, none before it.
            if self._seen and not self._previous and len(frame.buttons) == 1:
                rim = CONFIRMATION_PRESSES[frame.rim_code].get(next(iter(frame.buttons)))
                if rim:
                    stored = {"code": frame.rim_code, "rim": rim}
                    self._store(stored)
        self.state = describe(frame.rim_code, stored.get("rim"))
        self._previous, self._seen = frame.buttons, True
        self.buttons = frame.buttons
        return self.state


# ---- write guard -----------------------------------------------------------

class RimMismatch(ValueError):
    pass


_live_lock = Lock()
_live_state: RimState | None = None
# The hidraw node the live state was read from. A reconnect creates a new node,
# so a state from the old connection never vouches for the new one.
_live_node: tuple[int, int, int] | None = None


def node_identity(fd: int) -> tuple[int, int, int]:
    """Identify an open hidraw node; it changes whenever the wheel reconnects."""
    node = os.fstat(fd)
    return node.st_dev, node.st_ino, node.st_rdev


def set_live_state(state: RimState | None, node: tuple[int, int, int] | None = None) -> None:
    global _live_state, _live_node
    with _live_lock:
        _live_state = state
        _live_node = node if state is not None else None


def live_state(node: tuple[int, int, int] | None = None) -> RimState | None:
    """The last observed rim; with ``node``, only when it was read from that same hidraw node."""
    with _live_lock:
        if node is not None and _live_node is not None and _live_node != node:
            return None
        return _live_state


PROBE_TIMEOUT = 0.5
UNDETECTED = ("Couldn't detect the mounted rim; open the Lighting tab or reconnect the wheel.")


def find_wheel_input():
    """Return (hidraw path, base serial) for the connected wheel, or raise ValueError."""
    import alpha_profile
    profile = alpha_profile.select_wheel()
    if profile.raw_path is None:
        raise ValueError("The wheel has no readable hidraw node.")
    return profile.raw_path, profile.usb_serial


def probe_rim(timeout: float = PROBE_TIMEOUT) -> RimState | None:
    """Read one input report 01 (read-only, bounded wait) and return the rim, or None."""
    import select
    import time
    try:
        path, serial = find_wheel_input()
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except (OSError, ValueError):
        return None
    try:
        node = node_identity(fd)
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            if not select.select([fd], [], [], left)[0]:
                break
            try:
                data = os.read(fd, 64)
            except BlockingIOError:
                continue
            if data[:1] == bytes((REPORT_ID,)) and len(data) >= MIN_REPORT:
                state = RimTracker(serial).feed(data)
                set_live_state(state, node)
                return state
    except OSError:
        set_live_state(None)        # the wheel went away: nothing observed before still applies
    finally:
        os.close(fd)
    return None


def require_rim(target: str, state: RimState | None = None, node: tuple[int, int, int] | None = None) -> None:
    """Raise unless the observed rim is the target family for a rim-specific write.

    Fails closed: with nothing observed it reads one report from the wheel, and
    refuses if the rim still cannot be determined. ``node`` is the hidraw node
    about to be written; a state observed on another node (an earlier
    connection) is ignored and the rim is read again.
    """
    state = state if state is not None else live_state(node)
    if state is None:
        state = probe_rim()
        if state is not None and node is not None and live_state(node) is not state:
            state = None
    if state is None:
        raise RimMismatch(UNDETECTED)
    if not state.mounted:
        raise RimMismatch(f"No rim is mounted; {target} settings were not written.")
    if state.ambiguous:
        raise RimMismatch(f"The mounted rim is {state.name} and not confirmed; "
                          f"{target} settings were not written.")
    if state.family != target:
        raise RimMismatch(f"The mounted rim is {state.name}, not {target}; "
                          f"{target} settings were not written.")
