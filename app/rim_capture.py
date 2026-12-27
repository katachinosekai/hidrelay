"""Opt-in rim capture: build, scrub, preview, save and send one small JSON report.

Nothing here talks to the wheel. The raw profile comes from collect_capture(), which the
lighting code supplies; this module only shapes it into the hidrelay-rim-capture/1 payload,
refuses anything that looks personal, and posts it (only after the user agrees) to the report
relay. Nothing is ever sent without the user pressing Send on the exact JSON shown.
"""

from dataclasses import dataclass
import getpass
import json
import os
from pathlib import Path
import platform
import re
import socket
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import uuid

import device_registry as registry
import rim_lighting

SCHEMA = "hidrelay-rim-capture/1"
MAX_BYTES = 16 * 1024
MAX_NOTE = 500
PROFILE_REPORT_ID = 0x90
INPUT_REPORT_ID = 0x01
ALLOWED_REPORT_IDS = frozenset((PROFILE_REPORT_ID, INPUT_REPORT_ID))
PROFILE_BYTES = 241                 # 482 hex characters
MAX_INPUT_BYTES = 64
RELAY_URL = "https://pzlauncher-report-relay.katachinosekai.workers.dev"
APP_NAME = "hidrelay"
REPORT_TYPE = "rim-capture"
TIMEOUT = 10.0
# The relay only accepts HIDRelay reports that name the client in this header,
# and caps a HIDRelay request body at 64 KiB.
CLIENT_HEADER = "X-Report-Client"
MAX_REQUEST_BYTES = 64 * 1024
ATTEMPTS = 2                        # one try and one retry

# Rim tiers come from the lighting tables. A capture is offered for tier B/C rims, for rims
# with a capture-needed part (such as the FX logo) and for unrecognized rims.
RIM_TIERS = dict(rim_lighting.TIERS)
OFFERED_TIERS = rim_lighting.CAPTURE_TIERS
UNRECOGNIZED_KEY = "unrecognized"


class CaptureError(Exception):
    """A capture could not be built, or could not be sent. The message is shown to the user."""


class PersonalDataError(CaptureError):
    """The payload still looks like it contains personal data, so it is never sent."""


class CaptureUnavailable(CaptureError):
    """The wheel profile could not be read for a capture."""


def tier_for(key):
    return RIM_TIERS.get(key)


def should_offer(key):
    """True for rims with any capture-needed part (tier B/C or a B sub-part) and for unrecognized rims."""
    if key.startswith(UNRECOGNIZED_KEY):
        return True
    rim = rim_lighting.for_key(key)
    return rim is not None and rim.needs_capture


def capture_purpose(key):
    """What a capture from this rim helps confirm, for the offer text (None when nothing is pending)."""
    if key.startswith(UNRECOGNIZED_KEY):
        return "support for this unrecognized rim"
    rim = rim_lighting.for_key(key)
    return rim.capture_purpose if rim is not None and rim.needs_capture else None


def model_key(rim_key, code):
    """Consent key per rim model; unrecognized rims are keyed by their code."""
    return rim_key if rim_key in RIM_TIERS else f"{UNRECOGNIZED_KEY}-{int(code)}"


# -- collection (wired to the lighting code) -----------------------------------------------
def _no_collector(rim):
    raise CaptureUnavailable("Reading the rim profile for a capture is not available in this build.")


_collector = _no_collector


def set_collector(function):
    """Install the function that reads the wheel: collect_capture(rim) -> dict (see build_payload)."""
    global _collector
    _collector = function or _no_collector


def collect_capture(rim):
    return _collector(rim)


# -- scrubbing -----------------------------------------------------------------------------
_REMOVED = "[removed]"
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\w)")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
_PATH = re.compile(r"(?:~|[A-Za-z]:\\|/(?:home|Users|root|run|media|mnt|dev|sys|proc|tmp|var|etc|usr|opt)\b)"
                   r"[^\s\"',;]*")
_USB_PATH = re.compile(r"\b\d{1,3}-\d{1,3}(?:\.\d{1,3})+(?::\d+(?:\.\d+)*)?\b|\b\d{1,3}-\d{1,3}:\d+\.\d+\b")
_SERIAL_LABEL = re.compile(r"(?i)\b(?:serial(?:\s*(?:no|number|#))?|s/?n|uniq|iserial|hostname|host|user(?:name)?)"
                           r"\s*[:=#]?\s*\S+")
# Underscored snake_case names (decoded field names) never match; a serial-like token has no underscores.
_LONG_TOKEN = re.compile(r"\b(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9-]{9,}\b")
_HEX_RUN = re.compile(r"\b[0-9A-Fa-f]{12,}\b")
# 64-bit Steam IDs (the individual-account range starts 7656119...).
_STEAM_ID = re.compile(r"(?<!\d)7656119\d{10}(?!\d)")
# All-digit serial numbers; no field the capture sends needs 8 or more digits.
_DIGIT_SERIAL = re.compile(r"(?<![\d.])\d{8,}(?![\d.]*\d)")
# Default Windows-style machine names such as DESKTOP-4F2K9QZ or LAPTOP-ABCDEFG.
_MACHINE_NAME = re.compile(r"(?i)\b(?:DESKTOP|LAPTOP|WIN)-[A-Za-z0-9]{4,15}\b")
_SAFE_LABEL = re.compile(r"[A-Za-z0-9 .,_()+/-]{0,64}")


def private_strings(extra=()):
    """Strings that identify this machine or user (case-insensitive matches are refused)."""
    found = {str(extra_item) for extra_item in extra if extra_item}
    for getter in (socket.gethostname, getpass.getuser, lambda: str(Path.home()),
                   lambda: Path.home().name, lambda: platform.node()):
        try:
            found.add(getter())
        except (OSError, KeyError, ImportError):
            pass
    return sorted((item for item in found if len(item) >= 3), key=len, reverse=True)


def _word_pattern(item):
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(item) + r"(?![A-Za-z0-9])", re.IGNORECASE)


def scrub_text(text, extra=()):
    """Replace anything personal-looking in free text. Not a guarantee: find_personal() verifies."""
    for item in private_strings(extra):
        text = _word_pattern(item).sub(_REMOVED, text)
    for pattern in (_SERIAL_LABEL, _EMAIL, _PATH, _USB_PATH, _IPV4, _IPV6, _MACHINE_NAME, _STEAM_ID,
                    _DIGIT_SERIAL, _LONG_TOKEN, _HEX_RUN):
        text = pattern.sub(_REMOVED, text)
    return text


def find_personal(text, extra=()):
    """Names of the kinds of personal data still visible in text (empty means clean)."""
    found = []
    for item in private_strings(extra):
        if _word_pattern(item).search(text):
            found.append("a machine or user name")
            break
    for label, pattern in (("a serial or host label", _SERIAL_LABEL), ("an email address", _EMAIL),
                           ("a file path", _PATH), ("a USB path", _USB_PATH), ("an IPv4 address", _IPV4),
                           ("an IPv6 address", _IPV6), ("a machine name", _MACHINE_NAME),
                           ("a Steam ID", _STEAM_ID), ("an all-digit serial number", _DIGIT_SERIAL),
                           ("a serial-like token", _LONG_TOKEN),
                           ("a long hex string", _HEX_RUN)):
        if pattern.search(text):
            found.append(label)
    return found


# -- payload -------------------------------------------------------------------------------
def _label(value, name, extra=()):
    if not isinstance(value, str):
        raise CaptureError(f"{name} must be text")
    value = scrub_text(value.strip(), extra)
    if not _SAFE_LABEL.fullmatch(value):
        raise CaptureError(f"{name} has unexpected characters")
    return value


def _number(value, name, low=0, high=0xFFFFFFFF):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise CaptureError(f"{name} must be a whole number from {low} to {high}")
    return value


def _hex_report(value, name, exact=None, maximum=None):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-f]{2})+", value.lower()):
        raise CaptureError(f"{name} must be hex bytes")
    data = bytes.fromhex(value)
    if (exact is not None and len(data) != exact) or (maximum is not None and len(data) > maximum):
        raise CaptureError(f"{name} has the wrong length")
    if data[0] not in ALLOWED_REPORT_IDS:
        raise CaptureError(f"{name} has report ID {data[0]:#04x}, which is not allowed in a capture")
    return data


def _decoded(value, extra, depth=0):
    """Decoded fields: names, numbers, booleans, short labels and lists of those only."""
    if depth > 3:
        raise CaptureError("decoded fields are nested too deeply")
    if isinstance(value, dict):
        if len(value) > 80:
            raise CaptureError("too many decoded fields")
        return {_label(str(key), "decoded field name", extra): _decoded(item, extra, depth + 1)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        if len(value) > 80:
            raise CaptureError("a decoded list is too long")
        return [_decoded(item, extra, depth + 1) for item in value]
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float) and abs(value) < 1e12:
        return round(value, 4)
    if isinstance(value, str):
        return _label(value, "decoded value", extra)
    raise CaptureError("decoded fields hold an unsupported value")


def app_version():
    try:
        import app_updater
        return app_updater.read_build(Path(__file__).resolve().parent).version
    except Exception:
        return "unknown"


def os_name():
    """Distribution name and version only, never the hostname or kernel build string."""
    try:
        info = platform.freedesktop_os_release()
        return scrub_text(f"{info.get('NAME', 'Linux')} {info.get('VERSION_ID', '')}".strip())[:64]
    except OSError:
        return "Linux"


def build_payload(raw, note="", *, version=None, os_label=None, extra_private=()):
    """Turn a collected capture into the allow-listed payload dict, scrubbing and verifying it.

    raw keys: base_model, usb_revision, firmware_number, rim_model, rim_code, detection_rule,
    profile_hex (report 0x90), idle_input_hex (input report 0x01), decoded.
    """
    extra = tuple(extra_private)
    if not isinstance(raw, dict):
        raise CaptureError("the capture is not a dictionary")
    note = scrub_text(str(note or "").strip(), extra)
    if len(note) > MAX_NOTE:
        raise CaptureError(f"the note is {len(note)} characters; the limit is {MAX_NOTE}")
    profile = _hex_report(raw.get("profile_hex"), "the 0x90 report", exact=PROFILE_BYTES)
    if profile[0] != PROFILE_REPORT_ID:
        raise CaptureError("the profile report must be report 0x90")
    idle = _hex_report(raw.get("idle_input_hex"), "the idle input snapshot", maximum=MAX_INPUT_BYTES)
    if idle[0] != INPUT_REPORT_ID:
        raise CaptureError("the idle input snapshot must be input report 0x01")
    payload = {
        "schema": SCHEMA,
        "hidrelay_version": _label(version or app_version(), "version", extra),
        "os": _label(os_label or os_name(), "OS name", extra),
        "base": {"model": _label(raw.get("base_model", ""), "base model", extra),
                 "usb_revision": _label(str(raw.get("usb_revision", "")), "USB revision", extra),
                 "firmware_number": _number(raw.get("firmware_number"), "firmware number", 0, 65535)},
        "rim": {"model": _label(raw.get("rim_model", ""), "rim model", extra),
                "code": _number(raw.get("rim_code"), "rim code", 0, 15),
                "detection_rule": _label(raw.get("detection_rule", ""), "detection rule", extra)},
        "report_90": profile.hex(),
        "idle_input_01": idle.hex(),
        "decoded": _decoded(raw.get("decoded", {}), extra),
        "note": note,
    }
    verify_payload(payload, extra)
    return payload


def _without_hex(payload):
    """The payload with the two report hex strings (which cannot be scanned meaningfully) removed."""
    return {key: value for key, value in payload.items() if key not in ("report_90", "idle_input_01")}


def verify_payload(payload, extra=()):
    """Final gate: size, schema and a personal-data scan of everything except the report bytes."""
    text = payload_json(payload)
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise CaptureError(f"the capture is {len(text.encode('utf-8'))} bytes; the limit is {MAX_BYTES}")
    if payload.get("schema") != SCHEMA:
        raise CaptureError("unknown capture schema")
    if len(payload.get("note", "")) > MAX_NOTE:
        raise CaptureError("the note is too long")
    found = find_personal(json.dumps(_without_hex(payload), sort_keys=True, ensure_ascii=False), extra)
    if found:
        raise PersonalDataError("The capture was not sent because it still looks like it contains "
                                + ", ".join(dict.fromkeys(found)) + ".")
    for key, wanted in (("report_90", PROFILE_REPORT_ID), ("idle_input_01", INPUT_REPORT_ID)):
        if bytes.fromhex(payload[key])[0] != wanted:
            raise CaptureError("a report in the capture has a report ID that is not allowed")


def payload_json(payload):
    """The one JSON text that is previewed, saved and sent."""
    return json.dumps(payload, indent=2, sort_keys=False, ensure_ascii=False) + "\n"


# -- save and send -------------------------------------------------------------------------
def save_to_file(payload, path):
    verify_payload(payload)
    path = Path(path)
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=".capture-", delete=False) as handle:
            handle.write(payload_json(payload))
        os.replace(handle.name, path)
    except OSError as error:
        raise CaptureError(f"Could not save the file: {error.strerror or error}") from error
    return path


def suggested_filename(payload):
    model = re.sub(r"[^a-z0-9]+", "-", payload["rim"]["model"].lower()).strip("-") or "rim"
    return f"hidrelay-rim-capture-{model}.json"


def _multipart(fields):
    boundary = uuid.uuid4().hex
    body = b"".join(
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n").encode()
        + value.encode("utf-8") + b"\r\n" for name, value in fields.items())
    return boundary, body + f"--{boundary}--\r\n".encode()


def send_capture(payload, *, url=RELAY_URL, timeout=TIMEOUT, attempts=ATTEMPTS, opener=urlopen):
    """POST the capture once, retrying a failed attempt once. Raises CaptureError with a plain message."""
    verify_payload(payload)
    fields = {"app": APP_NAME, "type": REPORT_TYPE, "version": payload["hidrelay_version"],
              "os": payload["os"], "happened": f"Rim capture: {payload['rim']['model']}",
              "payload": payload_json(payload)}
    boundary, body = _multipart(fields)
    if len(body) > MAX_REQUEST_BYTES:
        raise CaptureError(f"The capture is too large to send ({len(body)} bytes; "
                           f"the limit is {MAX_REQUEST_BYTES}).")
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}", "User-Agent": "HIDRelay",
               CLIENT_HEADER: APP_NAME}
    failure = "Could not reach the report relay."
    for _ in range(attempts):
        try:
            with opener(Request(url, data=body, headers=headers, method="POST"), timeout=timeout) as response:
                if 200 <= response.status < 300:
                    return
                failure = f"The report relay answered with status {response.status}."
        except HTTPError as error:
            failure = f"The report relay refused the capture ({error.code})."
            if error.code < 500 and error.code != 429:
                break           # a rejection (400, 403, 413, ...) will not change on retry
        except (URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            failure = f"Could not reach the report relay ({type(reason).__name__})."
    raise CaptureError(failure)


# -- consent memory ------------------------------------------------------------------------
SENT, NEVER = "sent", "never"


def consent_path():
    from app_dirs import state_dir
    return state_dir() / "rim-capture-consent.json"


class ConsentStore:
    """Remembers, per rim model, that the user chose Never or already sent a capture."""

    def __init__(self, path=None):
        self.path = Path(path) if path else consent_path()

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {key: value for key, value in data.items()
                if isinstance(key, str) and value in (SENT, NEVER)} if isinstance(data, dict) else {}

    def get(self, key):
        return self._read().get(key)

    def set(self, key, value):
        data = self._read()
        data[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, prefix=".consent-", delete=False) as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, indent=2, sort_keys=True)
        os.replace(handle.name, self.path)

    def should_ask(self, key):
        return self.get(key) is None
