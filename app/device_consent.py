"""Private, per-device records of explicit user opt-ins and warning acknowledgements."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tempfile


KINDS = ("experimental-ffb", "untested-settings", "untested-lighting")
_MARKER = b"acknowledged-v1\n"


def _directory() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config_home.is_absolute():
        config_home = Path.home() / ".config"
    return config_home / "hidrelay" / "device-consent"


def _private(info: os.stat_result) -> bool:
    return info.st_uid == os.geteuid() and not (info.st_mode & 0o077)


def _check_directory(directory: Path) -> None:
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or not _private(info):
        raise PermissionError("The device consent directory must be private")


def consent_key(kind: str, identity: dict) -> str:
    """Bind a consent to its kind and the exact device identity."""
    if kind not in KINDS:
        raise ValueError(f"Unknown consent kind: {kind}")
    if not identity or not all(isinstance(k, str) and isinstance(v, (str, type(None)))
                               for k, v in identity.items()):
        raise ValueError("Invalid device identity")
    if not identity.get("serial") and kind != "experimental-ffb":
        # Settings acknowledgements are per serial; without one there is nothing to bind to.
        raise ValueError("This wheelbase reports no USB serial number")
    data = json.dumps({"kind": kind, "identity": identity}, sort_keys=True)
    return sha256(data.encode("utf-8")).hexdigest()


def has_consent(kind: str, identity: dict) -> bool:
    try:
        key = consent_key(kind, identity)
        directory = _directory()
        _check_directory(directory)
        fd = os.open(directory / key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as marker:
            info = os.fstat(marker.fileno())
            return (stat.S_ISREG(info.st_mode) and _private(info)
                    and marker.read(len(_MARKER) + 1) == _MARKER)
    except (OSError, RuntimeError, ValueError):
        return False


def set_consent(kind: str, identity: dict, enabled: bool) -> None:
    if not isinstance(enabled, bool):
        raise ValueError("Consent must be enabled or disabled")
    key = consent_key(kind, identity)
    directory = _directory()
    if not enabled:
        try:
            _check_directory(directory)
            (directory / key).unlink()
        except FileNotFoundError:
            pass
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_directory(directory)
    with tempfile.NamedTemporaryFile(dir=directory, prefix="consent-", delete=False) as marker:
        temporary = Path(marker.name)
        try:
            marker.write(_MARKER)
            marker.close()
            temporary.replace(directory / key)
        finally:
            temporary.unlink(missing_ok=True)


def ffb_identity(report: dict) -> dict | None:
    """Identity for the experimental FFB opt-in, from a compatibility report."""
    descriptor = report.get("descriptor_sha256")
    if (report.get("ffb_tier") != "experimental" or not isinstance(descriptor, str)
            or not re.fullmatch(r"[0-9a-f]{64}", descriptor)):
        return None
    return {"model": report.get("model"), "usb_id": report.get("usb_id"),
            "usb_revision": report.get("usb_revision"), "descriptor_sha256": descriptor}


def experimental_ffb_enabled(report: dict) -> bool:
    identity = ffb_identity(report)
    return identity is not None and has_consent("experimental-ffb", identity)


def set_experimental_ffb(report: dict, enabled: bool) -> None:
    identity = ffb_identity(report)
    if identity is None:
        if enabled:
            raise ValueError("Experimental force feedback is only for layout-validated, untested Alpha models")
        return
    set_consent("experimental-ffb", identity, enabled)


def ffb_tier_allowed(profile) -> bool:
    """Verified bases may output; layout-validated untested bases need the explicit opt-in."""
    if profile.verified and profile.output_matches:
        return True
    return profile.experimental and experimental_ffb_enabled(profile.diagnostics())
