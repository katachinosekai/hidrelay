"""Per-rim lighting tables and checks for the shared 241-byte 0x90 profile.

Every modern SIMAGIC rim uses the same logical profile image (report 0x90,
bytes 1-240). Rims differ only in which slots they use. This module keeps those
differences as data (``RimLighting``) and provides the rim-agnostic parts:

- a structural check of a profile read from the wheel (``check_profile``),
- the decoded fields that HIDRelay may edit (``decoded_offsets``, ``decode``),
- the documented wheel-side clean-up of bytes a rim does not use
  (``opaque_change_allowed``) and the semantic readback comparison built on it
  (``readback_mismatches``),
- a read-only capture of a profile for support requests (``capture_profile``).

Nothing here opens a device. Byte meanings come from the clean-room profile map
(protocol facts only); offsets are decimal and include the report ID.
"""

from dataclasses import dataclass, field
from hashlib import sha256

import device_registry as registry


PROFILE_ID = 0x90
PROFILE_SIZE = 241
BINDING_SLOTS = range(1, 41)          # button-assignment table
STAGE_THRESHOLDS = range(41, 50)      # stage thresholds, percent, lowest stage last
REDLINE_THRESHOLD = 50                # threshold of stage 0
THRESHOLDS = range(41, 51)
LED_SLOTS = range(51, 81)             # individual LEDs: palette << 4 | effect
MATRIX_START = 81                     # RPM matrix: 81 + 10 * column + stage
MATRIX_STAGES = 10
MATRIX_COLUMNS = 15
MATRIX_SLOTS = range(MATRIX_START, MATRIX_START + MATRIX_STAGES * MATRIX_COLUMNS)
BRIGHTNESS = 231
MODE = 232
CLUTCH_VALUE = 233
UNDECODED_234 = 234                    # meaning unknown; may follow 231 after some writes, the wheel resets it
OPAQUE_235 = 235                       # not a firmware version: flips 0x31/0x00 on its own
TAIL = range(236, 241)

PALETTE = ("Red", "Orange", "Yellow", "Green", "Blue", "Cyan", "Purple", "White", "Off")  # 1..9
EFFECTS = ("Static", "ABS", "Traction Control", "Pit Limiter", "DRS", "Flag")             # 0..5
FLASH_BIT = 0x08

# Wheel-side clean-up observed on the GTS (stale bytes in unused slots -> sanitized read):
# unused binding slots reset to 0, the clutch value reset to its default 0x32,
# byte 234 set to 0x01, and the nibble rules below for unused LED and matrix slots.
CLUTCH_DEFAULT = 0x32
UNDECODED_234_DEFAULT = 0x01


TIER_EDITABLE = "A"          # offline evidence: editable behind the safety checks
TIER_CAPTURE = "B"           # display-only until an owner's read-only capture confirms the layout
TIER_DISPLAY = "C"           # display-only; no host lighting writer is documented
CAPTURE_TIERS = frozenset((TIER_CAPTURE, TIER_DISPLAY))

ALL_EDITABLE = frozenset({"buttons", "brightness", "thresholds", "rev_colors", "redline"})


@dataclass(frozen=True)
class RimLighting:
    """What one rim uses in the shared profile."""

    key: str                                   # device_registry key
    buttons: tuple[tuple[str, int], ...]       # lighting LED name -> LED slot (buttons, encoders, extras)
    rev_columns: int                           # RPM matrix columns that drive LEDs (0: none editable)
    sentinels: tuple[tuple[int, int], ...]     # fixed bytes this rim always reports
    unused_bindings: frozenset[int]            # binding slots the rim has no control for
    editable: frozenset[str] = ALL_EDITABLE
    tier: str = TIER_EDITABLE
    tested: bool = False                       # physically tested with HIDRelay (GTS only)
    colour_only: frozenset[str] = frozenset()  # LEDs whose effect is kept as read
    # Parts that stay display-only until a capture confirms them, named for the capture offer.
    capture_parts: tuple[str, ...] = ()

    @property
    def family(self) -> str:
        return registry.RIMS_BY_KEY[self.key].name

    @property
    def rim_code(self) -> int:
        return registry.RIMS_BY_KEY[self.key].selector

    @property
    def button_offsets(self) -> dict[str, int]:
        return dict(self.buttons)

    @property
    def matrix_slots(self) -> range:
        return range(MATRIX_START, MATRIX_START + MATRIX_STAGES * self.rev_columns)

    @property
    def lighting_editable(self) -> bool:
        """Whether HIDRelay offers any lighting editor for this rim (tier A)."""
        return self.tier == TIER_EDITABLE and bool(self.editable)

    @property
    def needs_capture(self) -> bool:
        """Whether a capture from this rim would confirm something HIDRelay does not edit yet."""
        return self.tier in CAPTURE_TIERS or bool(self.capture_parts)

    @property
    def capture_purpose(self) -> str:
        if self.capture_parts:
            return " and ".join(self.capture_parts)
        return f"{self.family} lighting"


# Sources (facts derived from protocol observation, no vendor code):
#   WC = per-rim control table (LED byte, assignment byte and axis-button option of each control)
#   LJ = per-rim lighting slots (button, encoder, extra-light and RPM slots)
#   IL = firmware lamp model (lamps read at 51 + i, matrix columns)
# Every LED offset below was checked against WC LED bytes for every layout row of the family.
# Unused bindings: slots 1-40 with no WC assignment byte, minus paddles 13/14 and the clutch
# button-mode slots 24/27 (WC axis-button option), which every rim except the GTS uses.
# Sentinels are only known for the GTS. Every other rim has
# none. Untested tier A rims are still editable behind the per-device
# "not physically tested" acknowledgement: byte 235 is opaque for every rim (preserved, never
# written), and the rim is identified by its rim code, so no
# sentinel is needed. Tier B/C rims always fail the check (display-only plus capture).

GTS = RimLighting(
    key="gts",
    # Each button's colour and assignment live in its own byte (verified on the wheel).
    buttons=(("B1", 51), ("B2", 52), ("B3", 53), ("B4", 54), ("B5", 55), ("B6", 56), ("B7", 57)),
    rev_columns=9,
    # The GTS always reports these identity entries; a cheap rim sanity check.
    sentinels=((19, 0x12), (21, 0x14)),
    unused_bindings=frozenset({8, 24, 27, *range(33, 41)}),
    tested=True,
)

GTC = RimLighting(
    key="gtc",
    # WC gtc layouts 0/1 LED bytes; LJ gtc button slots + extra lights 59/60; IL gtc: 8 buttons + 2 extras.
    buttons=(("Bottom left", 51), ("Lower left", 52), ("Upper outer left", 53), ("Upper inner left", 54),
             ("Upper outer right", 55), ("Lower right", 56), ("Bottom right", 57), ("Upper inner right", 58),
             # Standalone LED entries; which physical light they are is unresolved (unlabelled).
             ("Indicator 1", 59), ("Indicator 2", 60)),
    rev_columns=9,                 # LJ RPM slots 9; IL matrix columns 0-8
    sentinels=(),
    unused_bindings=frozenset({19, 21}),
)

_FX_BUTTONS = (("Bottom left", 51), ("Lower left", 52), ("Middle inner left", 53), ("Middle outer left", 54),
               ("Top outer left", 55), ("Top inner left", 56), ("Top inner right", 57), ("Top outer right", 58),
               ("Middle outer right", 59), ("Middle inner right", 60), ("Lower right", 61), ("Bottom right", 62))

FX_PRO = RimLighting(
    key="fx_pro",
    # WC fxpro layouts 0/1: buttons 51-62 (bottom right 62 has an LED but no binding),
    # rotaries R2 63, R4 64, R3 65, R1 66, R5 67, side lights 68-73. IL fxpro: 12 buttons + 11 extras.
    buttons=_FX_BUTTONS + (("Rotary 2", 63), ("Rotary 4", 64), ("Rotary 3", 65), ("Rotary 1", 66),
                           ("Rotary 5", 67), ("Side light 1", 68), ("Side light 2", 69), ("Side light 3", 70),
                           ("Side light 4", 71), ("Side light 5", 72), ("Side light 6", 73)),
    rev_columns=15,                # LJ RPM slots 15; IL matrix columns 0-14
    sentinels=(),
    unused_bindings=frozenset(),
    # The side lights' timed "show on change" effect is modelled (IL) but untested: colours only.
    colour_only=frozenset(f"Side light {n}" for n in range(1, 7)),
)

FX = RimLighting(
    key="fx",
    # WC fx layouts 0/1: buttons 51-62, rotaries R2 63, R3 64, R1 65. IL fx: 12 buttons + 3 extras.
    buttons=_FX_BUTTONS + (("Rotary 2", 63), ("Rotary 3", 64), ("Rotary 1", 65)),
    # The logo is driven by the matrix, but LJ (15 replicated columns) and IL (5 positions)
    # disagree, so the matrix stays opaque and display-only (tier B part).
    rev_columns=0,
    sentinels=(),
    unused_bindings=frozenset({23, 31, 32}),
    editable=frozenset({"buttons", "brightness"}),
    capture_parts=("FX logo lighting",),
)

GT_NEO = RimLighting(
    key="gt_neo",
    # WC gtneo layouts 0-3 (LED offsets identical across layouts); LJ gtneo. No firmware model.
    buttons=(("Outer left", 51), ("Top left", 52), ("Upper left", 53), ("Middle left", 54), ("Lower left", 55),
             ("Lower right", 56), ("Middle right", 57), ("Upper right", 58), ("Top right", 59), ("Outer right", 60),
             ("Rotary 1", 61), ("Rotary 4", 62), ("Rotary 2", 63), ("Rotary 3", 64)),
    rev_columns=15,                # LJ RPM slots 15
    sentinels=(),
    unused_bindings=frozenset(),
    editable=frozenset(),
    tier=TIER_CAPTURE,
)

NEO_X = RimLighting(
    key="neo_x",
    # WC neox layouts 0/1 (LED offsets identical); LJ neox. No firmware model.
    buttons=(("Lower outer right", 51), ("Lower inner right", 52), ("Upper outer right", 53),
             ("Upper inner right", 54), ("Upper inner left", 55), ("Upper outer left", 56),
             ("Lower inner left", 57), ("Lower outer left", 58), ("Rotary 1", 59), ("Rotary 2", 60)),
    rev_columns=9,                 # LJ RPM slots 9
    sentinels=(),
    unused_bindings=frozenset({19, 21, *range(33, 37)}),
    editable=frozenset(),
    tier=TIER_CAPTURE,
)

# GT1/GT4: lighting is set on the rim itself; no host writer or layout (LJ RPM slots null),
# and they share rim code 1, so a write could not be targeted safely.
GT1 = RimLighting("gt1", (), 0, (), frozenset(), editable=frozenset(), tier=TIER_DISPLAY)
GT4 = RimLighting("gt4", (), 0, (), frozenset(), editable=frozenset(), tier=TIER_DISPLAY)

RIMS = {rim.key: rim for rim in (GTS, GTC, FX_PRO, FX, GT_NEO, NEO_X, GT1, GT4)}
TIERS = {key: rim.tier for key, rim in RIMS.items()}


def for_family(family: str | None) -> RimLighting | None:
    return next((rim for rim in RIMS.values() if rim.family == family), None)


def for_key(key: str | None) -> RimLighting | None:
    return RIMS.get(key)



def _cell(value: int) -> tuple[int, int]:
    return value >> 4, value & 0x0F


@dataclass(frozen=True)
class Problem:
    """One failed structural check, named so the user can report it."""

    field: str
    offset: int | None
    value: int | None
    expected: str

    def __str__(self):
        if self.offset is None and self.value is None:
            return f"{self.field}: {self.expected}"
        if self.offset is None:
            return f"{self.field} is {self.value}; expected {self.expected}"
        return f"{self.field} (byte {self.offset}) is 0x{self.value:02x}; expected {self.expected}"


def check_profile(report: bytes, rim: RimLighting) -> list[Problem]:
    """Return every structural problem in a profile read; an empty list means editable.

    Bytes the rim does not use are opaque and are not checked.
    """
    if not isinstance(report, (bytes, bytearray)) or len(report) != PROFILE_SIZE:
        size = len(report) if isinstance(report, (bytes, bytearray)) else None
        return [Problem("Profile length", None, size, f"{PROFILE_SIZE} bytes")]
    problems = []
    if not rim.lighting_editable:
        problems.append(Problem(f"{rim.family} lighting", None, None,
                                "lighting control needs a capture from this rim"))
    if report[0] != PROFILE_ID:
        problems.append(Problem("Report ID", 0, report[0], f"0x{PROFILE_ID:02x}"))
    previous = None
    for offset in THRESHOLDS:
        value = report[offset]
        name = "Redline threshold" if offset == REDLINE_THRESHOLD else f"RPM stage {offset - 40} threshold"
        if value > 100:
            problems.append(Problem(name, offset, value, "0-100"))
        elif previous is not None and value < previous:
            problems.append(Problem(name, offset, value, f"at least the previous stage ({previous})"))
        previous = value if value <= 100 else previous
    for name, offset in rim.buttons:
        palette, effect = _cell(report[offset])
        if not 1 <= palette <= len(PALETTE) or effect >= len(EFFECTS):
            problems.append(Problem(f"{name} lighting", offset, report[offset],
                                    "colour 1-9 and effect 0-5"))
    for offset in rim.matrix_slots:
        palette, mode = _cell(report[offset])
        if not 1 <= palette <= len(PALETTE) or mode & 7 >= len(EFFECTS):
            column, stage = divmod(offset - MATRIX_START, MATRIX_STAGES)
            problems.append(Problem(f"RPM LED {column + 1} stage {stage} cell", offset, report[offset],
                                    "colour 1-9 and effect 0-5"))
    if report[BRIGHTNESS] > 100:
        problems.append(Problem("Brightness", BRIGHTNESS, report[BRIGHTNESS], "0-100"))
    for offset, value in rim.sentinels:
        if report[offset] != value:
            problems.append(Problem(f"{rim.family} identity entry", offset, report[offset], f"0x{value:02x}"))
    return problems


def decoded_offsets(rim: RimLighting) -> frozenset[int]:
    """The bytes HIDRelay decodes for this rim; all other bytes are copied verbatim."""
    return frozenset((*THRESHOLDS, *(offset for _, offset in rim.buttons), *rim.matrix_slots, BRIGHTNESS))


def decode(report: bytes, rim: RimLighting) -> dict:
    """Decode the fields HIDRelay understands, as plain JSON-friendly values."""
    buttons = {}
    for name, offset in rim.buttons:
        palette, effect = _cell(report[offset])
        buttons[name] = {
            "color": PALETTE[palette - 1] if 1 <= palette <= len(PALETTE) else None,
            "effect": EFFECTS[effect] if effect < len(EFFECTS) else None,
        }
    return {
        "buttons": buttons,
        "rpm_thresholds": list(report[STAGE_THRESHOLDS.start:STAGE_THRESHOLDS.stop]),
        "rpm_redline": report[REDLINE_THRESHOLD],
        "rpm_matrix": report[rim.matrix_slots.start:rim.matrix_slots.stop].hex(),
        "brightness": report[BRIGHTNESS],
    }


def _led_rule(value: int) -> int:
    palette, effect = _cell(value)
    return (8 if palette > 9 else palette) << 4 | (0 if effect >= 7 else effect)


def _matrix_rule(value: int) -> int:
    palette, mode = _cell(value)
    return (8 if palette > 9 else palette) << 4 | (mode & FLASH_BIT if mode & 7 == 7 else mode)


def opaque_change_allowed(rim: RimLighting, offset: int, before: int, after: int,
                          brightness: int | None = None) -> bool:
    """Whether the wheel may turn ``before`` into ``after`` at an opaque byte.

    The documented clean-up only. Everything else must stay exactly as read.
    ``brightness`` is the brightness written in the same report: byte 234 is
    undecoded, so it may also follow byte 231 after some writes.
    """
    if after == before:
        return True
    if offset in rim.unused_bindings:
        return after == 0
    if offset in LED_SLOTS and offset not in rim.button_offsets.values():
        return after == _led_rule(before)
    if offset in MATRIX_SLOTS and offset not in rim.matrix_slots:
        return after == _matrix_rule(before)
    if offset == CLUTCH_VALUE:
        return after == CLUTCH_DEFAULT
    if offset == UNDECODED_234:
        return after == UNDECODED_234_DEFAULT or after == brightness
    if offset == OPAQUE_235:
        return True   # the wheel changes it on its own; HIDRelay never writes it
    return False


def readback_mismatches(rim: RimLighting, base: bytes, expected: bytes, readback: bytes) -> list[str]:
    """Compare a readback with the report that was written.

    Decoded bytes must match ``expected`` exactly (written fields and the other
    decoded fields, which ``expected`` copied from ``base``). Opaque bytes may
    differ from ``base`` only within the documented clean-up.
    """
    if len(readback) != PROFILE_SIZE or readback[0] != PROFILE_ID:
        return ["the readback is not a complete lighting profile"]
    decoded = decoded_offsets(rim)
    mismatches = []
    for offset in range(1, PROFILE_SIZE):
        if offset in decoded:
            if readback[offset] != expected[offset]:
                mismatches.append(f"byte {offset} reads 0x{readback[offset]:02x}, "
                                  f"wrote 0x{expected[offset]:02x}")
        elif not opaque_change_allowed(rim, offset, base[offset], readback[offset], expected[BRIGHTNESS]):
            mismatches.append(f"byte {offset} changed from 0x{base[offset]:02x} to 0x{readback[offset]:02x}")
    return mismatches


def capture_profile(report: bytes, rim: RimLighting | None = GTS, *, rim_code: int | None = None) -> dict:
    """Return the raw profile plus decoded fields and check results for a capture export.

    The profile holds no serial number or other personal data. The result is
    JSON-serializable; the export format and transport are the caller's.
    """
    report = bytes(report)
    capture = {
        "profile_report": f"0x{PROFILE_ID:02x}",
        "length": len(report),
        "raw_hex": report.hex(),
        "sha256": sha256(report).hexdigest(),
        "rim": rim.key if rim else None,
        "rim_code": rim_code if rim_code is not None else (rim.rim_code if rim else None),
    }
    if rim is None:
        capture.update(decoded=None, problems=["no lighting table for this rim"])
        return capture
    problems = check_profile(report, rim)
    capture["problems"] = [str(problem) for problem in problems]
    capture["decoded"] = decode(report, rim) if len(report) == PROFILE_SIZE else None
    return capture


def snake_case(name: str) -> str:
    """A decoded field name for a capture: lower case words joined by underscores."""
    return "_".join("".join(ch if ch.isalnum() else " " for ch in name.lower()).split())


def capture_fields(report: bytes, rim: RimLighting | None) -> dict:
    """Decoded fields for a rim capture: snake_case names, short labels and numbers only.

    The raw matrix is not repeated here (it travels in the profile hex).
    """
    report = bytes(report)
    if len(report) != PROFILE_SIZE or report[0] != PROFILE_ID:
        return {"profile_valid": False}
    fields = {
        "profile_valid": True,
        "rim_table": rim.key if rim else None,
        "tier": rim.tier if rim else None,
        "rpm_thresholds": list(report[STAGE_THRESHOLDS.start:STAGE_THRESHOLDS.stop]),
        "rpm_redline": report[REDLINE_THRESHOLD],
        "brightness": report[BRIGHTNESS],
    }
    if rim is None:
        return fields
    leds = {}
    for name, offset in rim.buttons:
        palette, effect = _cell(report[offset])
        leds[snake_case(name)] = {
            "offset": offset,
            "color": snake_case(PALETTE[palette - 1]) if 1 <= palette <= len(PALETTE) else None,
            "effect": snake_case(EFFECTS[effect]) if effect < len(EFFECTS) else None,
        }
    fields["leds"] = leds
    fields["rev_columns"] = rim.rev_columns
    fields["problems"] = [{"field": snake_case(problem.field), "offset": problem.offset, "value": problem.value}
                          for problem in check_profile(report, rim)]
    return fields
