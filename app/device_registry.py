"""Data-driven registry of SIMAGIC wheelbase and rim families.

The registry holds protocol facts only: USB IDs, USB product strings, report
selectors, field encodings and control counts. Every lookup returns an explicit
"unrecognized" result instead of guessing when the facts do not match.

Sources, cross-checked where both cover a fact:
- JacKeTUs/simagic-ff (GPL-2.0, commit 6fa8c4bc): USB IDs, the Alpha output
  report, and the 0x80/0x81 settings offsets 2-23 and 55.
- Interoperability analysis of the device protocol, from device reports, the
  configuration traffic of the vendor's software and analysis of that software
  (protocol facts only; no vendor code or assets are included): the base
  identity matrix, Alpha firmware model bands, EVO torque codes, rim selector
  codes, direct rim USB IDs and control counts. Verified on real hardware
  where noted.
"""

from dataclasses import dataclass, field
from pathlib import Path


UNRECOGNIZED = "unrecognized SIMAGIC device"

# SIMAGIC's own USB vendor ID. 0x0483 is STMicroelectronics' generic ID, so it
# only identifies SIMAGIC hardware together with a registered product ID.
SIMAGIC_VID = 0x3670
ST_VID = 0x0483

ALPHA_ULTIMATE_DESCRIPTOR_SHA256 = "df322f37912fd5a0bf2da4d98ece10f932214a5160def841161d23fa8a0cc157"

# Settings fields whose offsets, widths and ranges agree in both sources for
# every Alpha-protocol base (feature report 0x81 bytes 2-22, write groups
# 80 01 and 80 02).
_SHARED_ALPHA_FIELDS = frozenset((
    "max_angle", "ff_strength", "wheel_rotation_speed", "mechanical_centering",
    "mechanical_damper", "center_damper", "mechanical_friction", "game_centering",
    "game_inertia", "game_damper", "game_friction", "angle_lock", "feedback_detail",
    "angle_lock_strength", "mechanical_inertia",
))
UNTESTED_SAFE_FIELDS = _SHARED_ALPHA_FIELDS
# Physically confirmed on the verified Alpha Ultimate only. Byte 6, 19, 23 and
# 50 encodings come from one source, or the sources disagree.
_ULTIMATE_FIELDS = _SHARED_ALPHA_FIELDS | {"smoothness", "feedback_frequency", "max_torque", "filter_level"}

# Fields that can reverse the wheel, change its travel or lock, raise its
# torque or move its RF link. Option (a) confirms every change to these (for
# ff_strength, only reversed or negative values). wheel_channel (RF, status
# byte 55) is read-only today; it is listed so any future write stays gated.
CRITICAL_FIELDS = frozenset(("max_angle", "angle_lock", "angle_lock_strength", "ff_strength",
                             "max_torque", "wheel_channel"))

EVO_FFB_REASON = ("EVO-series bases use a different status and settings protocol. HIDRelay has not "
                  "validated their force-feedback output, so it never sends force feedback to them.")


@dataclass(frozen=True)
class BaseFamily:
    key: str
    name: str
    usb_ids: tuple[tuple[int, int], ...]
    protocol: str  # "alpha" or "evo"
    product_names: tuple[str, ...] = ()
    torque_codes: tuple[int, ...] = ()  # EVO feature report 0x23 byte 5
    verified_descriptors: tuple[str, ...] = ()
    settings_fields: frozenset = field(default_factory=frozenset)
    settings_tested: bool = False


BASES = (
    BaseFamily("alpha_mini", "Alpha Mini", ((ST_VID, 0x0522),), "alpha", ("Alpha Mini",),
               settings_fields=_SHARED_ALPHA_FIELDS),
    BaseFamily("alpha", "Alpha", ((ST_VID, 0x0522),), "alpha", ("Alpha",),
               settings_fields=_SHARED_ALPHA_FIELDS),
    BaseFamily("alpha_ultimate", "Alpha Ultimate", ((ST_VID, 0x0522),), "alpha", ("Alpha Ultimate",),
               verified_descriptors=(ALPHA_ULTIMATE_DESCRIPTOR_SHA256,),
               settings_fields=_ULTIMATE_FIELDS, settings_tested=True),
    BaseFamily("evo_sport", "EVO Sport", ((SIMAGIC_VID, 0x0500),), "evo", torque_codes=(9,)),
    BaseFamily("evo", "EVO", ((SIMAGIC_VID, 0x0500),), "evo", torque_codes=(12,)),
    BaseFamily("evo_pro", "EVO Pro", ((SIMAGIC_VID, 0x0501),), "evo", torque_codes=(18,)),
    BaseFamily("evo_ultra", "EVO Ultra", ((SIMAGIC_VID, 0x0502),), "evo"),
)
BASES_BY_KEY = {base.key: base for base in BASES}

# Alpha firmware word (feature report 0x81 bytes 58-59, little endian) bands.
# Cross-checks the USB product string and names the firmware model in the
# status panel. 0 and 0xFFFF are not valid words.
ALPHA_FIRMWARE_BANDS = (
    (1, 5999, "alpha_mini"), (6000, 6999, "alpha"), (7000, 7999, "alpha_mini"),
    (8000, 9999, "alpha_ultimate"), (10000, 15999, "alpha_mini"), (16000, 16999, "alpha"),
    (17000, 17999, "alpha_mini"), (18000, 65534, "alpha_ultimate"),
)


@dataclass(frozen=True)
class RimLayout:
    buttons: int
    rotaries: int = 0
    thumb_wheels: int = 0
    seven_way: int = 0
    push_knobs: int = 0
    shift_paddles: int = 2
    clutch_paddles: int = 2
    display: bool = False
    rpm_lights: bool = False


@dataclass(frozen=True)
class RimFamily:
    key: str
    name: str
    selector: int  # low nibble of base input report 1, bytes 28-29
    direct_usb: tuple[int, int]
    direct_product: str | None  # USB product string when the direct ID is shared
    digital_inputs: int
    layout: RimLayout


# Rim selector location in the base's input report 1 (offsets include the ID).
RIM_SELECTOR_OFFSET = 28
RIM_SELECTOR_MASK = 0x0F
NO_RIM_SELECTOR = 0

RIMS = (
    RimFamily("fx", "FX", 2, (ST_VID, 0x0529), "FX Wheel", 35,
              RimLayout(12, rotaries=3, thumb_wheels=4, seven_way=1)),
    RimFamily("fx_pro", "FX Pro", 3, (ST_VID, 0x0529), "FX Pro Wheel", 40,
              RimLayout(12, rotaries=5, thumb_wheels=4, seven_way=1, display=True, rpm_lights=True)),
    RimFamily("gt1", "GT1", 1, (ST_VID, 0x0524), "GT1", 14,
              RimLayout(4, push_knobs=2)),
    RimFamily("gt4", "GT4", 1, (ST_VID, 0x0524), "GT4", 30,
              RimLayout(8, seven_way=2, push_knobs=2)),
    RimFamily("gtc", "GTC", 4, (ST_VID, 0x0529), "GTC Wheel", 36,
              RimLayout(8, rotaries=2, thumb_wheels=4, seven_way=2, rpm_lights=True)),
    RimFamily("gts", "GTS", 5, (ST_VID, 0x0529), "GTS Wheel", 29,  # 27 from protocol analysis + knob presses 19/21 verified on a real GTS
              RimLayout(7, rotaries=2, seven_way=2, clutch_paddles=0, rpm_lights=True)),
    RimFamily("gt_neo", "GT Neo", 6, (SIMAGIC_VID, 0x0805), None, 38,
              RimLayout(10, rotaries=4, thumb_wheels=2, seven_way=2, rpm_lights=True)),
    RimFamily("neo_x", "Neo X", 11, (SIMAGIC_VID, 0x0808), None, 32,
              RimLayout(8, rotaries=2, thumb_wheels=2, seven_way=2, rpm_lights=True)),
)
RIMS_BY_KEY = {rim.key: rim for rim in RIMS}


@dataclass(frozen=True)
class BaseMatch:
    name: str
    family: BaseFamily | None
    candidates: tuple[BaseFamily, ...] = ()
    note: str = ""

    @property
    def recognized(self) -> bool:
        return self.family is not None


@dataclass(frozen=True)
class RimMatch:
    name: str
    family: RimFamily | None
    candidates: tuple[RimFamily, ...] = ()
    mounted: bool = True

    @property
    def recognized(self) -> bool:
        return self.family is not None


def _unrecognized_base(note=""):
    return BaseMatch(UNRECOGNIZED, None, (), note)


def _product(name: str | None) -> str:
    name = (name or "").strip().lower()
    # Linux may prepend the USB manufacturer to an already branded product name.
    return name.removeprefix("simagic ").removeprefix("simagic ")


def is_simagic_usb(vendor: int, product: int) -> bool:
    return vendor == SIMAGIC_VID or any(
        (vendor, product) in base.usb_ids for base in BASES
    ) or any((vendor, product) == rim.direct_usb for rim in RIMS)


def alpha_family_for_firmware(word: int) -> str | None:
    for lower, upper, key in ALPHA_FIRMWARE_BANDS:
        if lower <= word <= upper:
            return key
    return None


def identify_base(vendor: int, product: int, product_name: str | None = None, *,
                  torque_code: int | None = None, firmware_word: int | None = None) -> BaseMatch:
    """Return one family only when every available fact agrees."""
    families = tuple(base for base in BASES if (vendor, product) in base.usb_ids)
    if not families:
        return _unrecognized_base()
    if families[0].protocol == "alpha":
        name = _product(product_name)
        matches = [base for base in families if name in (p.lower() for p in base.product_names)]
        if len(matches) != 1:
            return _unrecognized_base("The USB product name is not a known Alpha-series model")
        base = matches[0]
        if firmware_word not in (None, 0) and alpha_family_for_firmware(firmware_word) != base.key:
            return _unrecognized_base("The firmware model band disagrees with the USB product name")
        return BaseMatch(base.name, base)
    if len(families) == 1 and not families[0].torque_codes:
        return BaseMatch(families[0].name, families[0])
    if torque_code is not None:
        matches = [base for base in families if torque_code in base.torque_codes]
        if len(matches) == 1:
            return BaseMatch(matches[0].name, matches[0])
        return _unrecognized_base("The EVO torque code is not a known model")
    names = " or ".join(base.name for base in families)
    return BaseMatch(f"{names} (model not confirmed)", None, families,
                     "Read the torque code to confirm the model")


def identify_rim_selector(selector: int) -> RimMatch:
    """Map a base-reported rim selector to a rim family without guessing."""
    selector &= RIM_SELECTOR_MASK
    if selector == NO_RIM_SELECTOR:
        return RimMatch("No rim", None, (), mounted=False)
    candidates = tuple(rim for rim in RIMS if rim.selector == selector)
    if len(candidates) == 1:
        return RimMatch(candidates[0].name, candidates[0], candidates)
    if candidates:
        names = " or ".join(rim.name for rim in candidates)
        return RimMatch(f"{names} (press a button to confirm)", None, candidates)
    return RimMatch(UNRECOGNIZED, None)


def identify_direct_rim(vendor: int, product: int, product_name: str | None = None) -> RimMatch:
    candidates = tuple(rim for rim in RIMS if rim.direct_usb == (vendor, product))
    if not candidates:
        return RimMatch(UNRECOGNIZED, None)
    if len(candidates) == 1 and candidates[0].direct_product is None:
        return RimMatch(candidates[0].name, candidates[0], candidates)
    name = _product(product_name)
    matches = [rim for rim in candidates if rim.direct_product and rim.direct_product.lower() == name]
    if len(matches) == 1:
        return RimMatch(matches[0].name, matches[0], candidates)
    return RimMatch(UNRECOGNIZED, None, candidates)


# Force feedback tiers.
FFB_VERIFIED = "verified"
FFB_EXPERIMENTAL = "experimental"
FFB_UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class FfbPolicy:
    tier: str
    reason: str

    @property
    def requires_opt_in(self) -> bool:
        return self.tier == FFB_EXPERIMENTAL


def ffb_policy(match: BaseMatch, *, descriptor_sha256: str | None, output_matches: bool,
               raw_available: bool = True) -> FfbPolicy:
    family = match.family
    if family is None:
        if match.candidates and all(base.protocol == "evo" for base in match.candidates):
            return FfbPolicy(FFB_UNAVAILABLE, EVO_FFB_REASON)
        return FfbPolicy(FFB_UNAVAILABLE, "HIDRelay does not recognize this device.")
    if family.protocol != "alpha":
        return FfbPolicy(FFB_UNAVAILABLE, EVO_FFB_REASON)
    if not raw_available:
        return FfbPolicy(FFB_UNAVAILABLE, "The raw HID output node is unavailable.")
    if not output_matches:
        return FfbPolicy(FFB_UNAVAILABLE,
                         "The HID descriptor's output reports do not match the validated Alpha layout.")
    if descriptor_sha256 in family.verified_descriptors:
        return FfbPolicy(FFB_VERIFIED, "Verified descriptor and output layout.")
    return FfbPolicy(FFB_EXPERIMENTAL,
                     f"The {family.name} output layout matches, but this descriptor is not physically "
                     "tested. Force feedback needs an explicit experimental opt-in.")


@dataclass(frozen=True)
class UsbRecognition:
    kind: str  # "base", "rim" or "unknown"
    name: str
    family_key: str | None
    usb_id: str
    path: Path
    serial: str | None
    ffb_reason: str | None = None

    def public(self) -> dict:
        return {"kind": self.kind, "name": self.name, "family": self.family_key,
                "usb_id": self.usb_id, "ffb_reason": self.ffb_reason}


def _attribute(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


def recognize_usb(vendor: int, product: int, product_name: str | None, path: Path,
                  serial: str | None = None) -> UsbRecognition | None:
    """Classify one USB device; return None for non-SIMAGIC hardware."""
    if not is_simagic_usb(vendor, product):
        return None
    usb_id = f"{vendor:04x}:{product:04x}"
    if any((vendor, product) in base.usb_ids for base in BASES):
        match = identify_base(vendor, product, product_name)
        policy = ffb_policy(match, descriptor_sha256=None, output_matches=False)
        key = match.family.key if match.family else None
        kind = "base" if match.recognized or match.candidates else "unknown"
        reason = policy.reason if kind == "base" and policy.reason == EVO_FFB_REASON else None
        return UsbRecognition(kind, match.name, key, usb_id, path, serial, reason)
    rim = identify_direct_rim(vendor, product, product_name)
    if rim.recognized:
        return UsbRecognition("rim", rim.name, rim.family.key, usb_id, path, serial,
                              "A directly connected rim has no motor.")
    return UsbRecognition("unknown", UNRECOGNIZED, None, usb_id, path, serial)


def scan_usb(root: Path = Path("/sys/bus/usb/devices")) -> list[UsbRecognition]:
    """Read-only sysfs scan of connected SIMAGIC USB devices."""
    found = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return found
    for entry in entries:
        vendor, product = _attribute(entry / "idVendor"), _attribute(entry / "idProduct")
        if vendor is None or product is None:
            continue
        try:
            vendor_id, product_id = int(vendor, 16), int(product, 16)
        except ValueError:
            continue
        recognition = recognize_usb(vendor_id, product_id, _attribute(entry / "product"), entry,
                                    _attribute(entry / "serial"))
        if recognition is not None:
            found.append(recognition)
    return found
