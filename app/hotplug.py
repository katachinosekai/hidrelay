"""Keep a bridge session alive across a physical wheel disconnect.

The bridge stops motor output as soon as the wheel disappears and keeps the
virtual wheel open so games keep their device. A wheel that reappears is
re-attached only after it proves to be the same wheel: same model, HID report
descriptor, USB revision, input capabilities and, when the wheel reports one,
USB serial number.
"""

from dataclasses import dataclass
import errno
import logging
from pathlib import Path
import time


# Errors that mean the device node went away rather than a protocol failure.
DISCONNECT_ERRNOS = frozenset({errno.ENODEV, errno.EIO, errno.ENXIO, errno.ESHUTDOWN, errno.EPIPE})
# Seconds between checks for a returning wheel while detached.
RETRY_SECONDS = 0.5
# Seconds a newly connected wheel may take for udev to create nodes and
# apply permissions before a failed verification counts as final.
SETTLE_SECONDS = 5.0
# Seconds the bridge waits for the wheel to return before ending the session.
DEFAULT_RECONNECT_SECONDS = 300

DISCONNECTED = "WHEEL DISCONNECTED"
RECONNECTED = "WHEEL RECONNECTED"
REJECTED = "WHEEL REJECTED"


class IdentityMismatch(ValueError):
    """A connected wheel is definitely not the wheel that started the session."""


def is_disconnect(error: OSError) -> bool:
    return error.errno in DISCONNECT_ERRNOS


def usb_serial(usb_path: Path) -> str | None:
    """Return the USB serial number, or None when the wheel does not report one."""
    try:
        serial = (Path(usb_path) / "serial").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return serial or None


def capability_fingerprint(capabilities) -> tuple:
    """Describe input capabilities without the live axis positions."""
    from evdev import ecodes as e

    axes = tuple(sorted((axis, info.min, info.max, info.resolution)
                        for axis, info in capabilities.get(e.EV_ABS, ())))
    return axes, tuple(sorted(capabilities.get(e.EV_KEY, ())))


@dataclass(frozen=True)
class WheelIdentity:
    model: str
    descriptor_sha256: str | None
    usb_revision: str | None
    output_matches: bool
    serial: str | None
    version: int | None
    capabilities: tuple

    @classmethod
    def read(cls, profile, source, capabilities):
        return cls(
            model=profile.model,
            descriptor_sha256=profile.descriptor_sha256,
            usb_revision=profile.usb_revision,
            output_matches=profile.output_matches,
            serial=usb_serial(profile.usb_path),
            version=source.native_identity()["version"],
            capabilities=capability_fingerprint(capabilities),
        )

    def require_same(self, other: "WheelIdentity") -> None:
        """Raise IdentityMismatch naming the first property that changed."""
        checks = (
            ("model", self.model, other.model),
            ("HID report descriptor", self.descriptor_sha256, other.descriptor_sha256),
            ("USB revision", self.usb_revision, other.usb_revision),
            ("output layout", self.output_matches, other.output_matches),
            ("input version", self.version, other.version),
            ("steering axes and buttons", self.capabilities, other.capabilities),
        )
        for label, expected, actual in checks:
            if expected != actual:
                if label == "model":
                    raise IdentityMismatch(f"Connected wheel is a SIMAGIC {actual}, "
                                           f"not the SIMAGIC {expected} that started this session")
                raise IdentityMismatch(f"Connected wheel has a different {label}")
        if self.serial is not None and other.serial != self.serial:
            raise IdentityMismatch("Connected wheel has a different USB serial number")


class Reconnector:
    """Throttle and log re-attach attempts after a disconnect.

    ``connections`` returns the keys of the wheels connected now, without
    opening them. ``attach`` opens, verifies and re-attaches the wheel and
    returns the new input source; it raises IdentityMismatch for a different
    wheel and any other ValueError or OSError while the wheel is settling.
    """

    def __init__(self, attach, connections, *, timeout=DEFAULT_RECONNECT_SECONDS,
                 retry=RETRY_SECONDS, settle=SETTLE_SECONDS, clock=time.monotonic):
        if timeout <= 0 or retry <= 0 or settle < 0:
            raise ValueError("Reconnect timing must be positive")
        self.attach = attach
        self.connections = connections
        self.timeout = timeout
        self.retry = retry
        self.settle = settle
        self.clock = clock
        self.detached_at = None
        self.next_attempt = 0.0
        self.first_seen = {}
        self.rejected = {}

    @property
    def detached(self) -> bool:
        return self.detached_at is not None

    def disconnect(self, reason) -> None:
        now = self.clock()
        self.detached_at = now
        self.next_attempt = now + self.retry
        self.first_seen.clear()
        self.rejected.clear()
        logging.warning("%s: %s. Motor output stopped; the virtual wheel stays connected. "
                        "Waiting up to %d s for the same wheel to return.",
                        DISCONNECTED, reason, round(self.timeout))

    def wait(self) -> float:
        """Seconds until the next attempt or the reconnect deadline."""
        now = self.clock()
        deadline = self.detached_at + self.timeout
        return max(0.0, min(self.next_attempt, deadline) - now)

    def poll(self):
        """Try to re-attach when due. Return the new source or None."""
        now = self.clock()
        if now >= self.detached_at + self.timeout:
            message = (f"The wheel did not reconnect within {round(self.timeout)} s"
                       if not self.rejected else
                       f"The original wheel did not reconnect within {round(self.timeout)} s; "
                       f"last rejection: {next(reversed(self.rejected.values()))}")
            raise OSError(errno.ENODEV, message)
        if now < self.next_attempt:
            return None
        self.next_attempt = now + self.retry
        try:
            connected = set(self.connections())
        except (OSError, ValueError):
            return None
        for key in list(self.first_seen):
            if key not in connected:
                del self.first_seen[key]
        for key in list(self.rejected):
            if key not in connected:
                del self.rejected[key]
        candidates = connected - set(self.rejected)
        if len(candidates) != 1 or len(connected) != 1:
            return None
        key = next(iter(candidates))
        first_seen = self.first_seen.setdefault(key, now)
        try:
            source = self.attach()
        except IdentityMismatch as error:
            self._reject(key, str(error))
            return None
        except (OSError, ValueError) as error:
            if now - first_seen >= self.settle:
                self._reject(key, f"Could not verify the reconnected wheel: {error}")
            return None
        offline = now - self.detached_at
        self.detached_at = None
        self.first_seen.clear()
        self.rejected.clear()
        logging.info("%s after %.1f s: identity verified; motor output resumed.", RECONNECTED, offline)
        return source

    def _reject(self, key, message) -> None:
        self.rejected[key] = message
        logging.error("%s: %s. Staying detached with motor output stopped; "
                      "reconnect the original wheel.", REJECTED, message)
