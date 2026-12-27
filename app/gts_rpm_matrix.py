"""Decode, recolour and render a rim's RPM matrix (9 LEDs on the GTS/GTC, 15 on the FX Pro).

Each LED (nine on the GTS) has a row of ten stage cells (``81 + 10 * LED + stage``):
cell = ``palette << 4 | flash << 3 | effect``. A canonical row holds the
redline (flashing) cells first, then the normal cells, then 0x95 (off).
"""

from dataclasses import dataclass


_REPORT_SIZE = 241
_REPORT_ID = 0x90
_STAGE_THRESHOLDS = slice(41, 50)
_REDLINE_THRESHOLD = 50
_MATRIX = slice(81, 171)
_LED_COUNT = 9            # GTS; other rims pass their own column count through the vectors
_MAX_LEDS = 15
_STAGE_COUNT = 9
_COLUMN_COUNT = 10
_NORMAL_MODE = 0x05
_REDLINE_MODE = 0x0D
_OFF = b"\x95"


@dataclass(frozen=True)
class RpmPalette:
    widths: tuple[int, ...]
    normal: tuple[int, ...]
    redline: tuple[int, ...]
    enabled: bool
    threshold: int


def _valid_vector(values: tuple[int, ...], minimum: int, maximum: int, count: int = _LED_COUNT) -> bool:
    return (isinstance(values, tuple) and len(values) == count
            and all(type(value) is int and minimum <= value <= maximum for value in values))


def render_matrix(palette: RpmPalette, thresholds: tuple[int, ...]) -> bytes:
    """Render the 90 matrix bytes while retaining the measured width of every LED row."""
    if not _valid_vector(thresholds, 0, 100, _STAGE_COUNT):
        raise ValueError("Enter nine GTS RPM stage thresholds from 0% to 100%")
    if not isinstance(palette, RpmPalette):
        raise ValueError("Expected a GTS RPM palette")
    if type(palette.threshold) is not int or not max(thresholds) <= palette.threshold <= 100:
        raise ValueError("Enter a redline threshold from the highest RPM stage through 100%")
    leds = len(palette.widths) if isinstance(palette.widths, tuple) else 0
    if (type(palette.enabled) is not bool or not 1 <= leds <= _MAX_LEDS
            or not _valid_vector(palette.widths, 1, _COLUMN_COUNT, leds)
            or not _valid_vector(palette.normal, 1, 9, leds) or not _valid_vector(palette.redline, 1, 9, leds)):
        raise ValueError("Unsupported GTS RPM palette")

    prefix = 1 + sum(value >= palette.threshold for value in thresholds) if palette.enabled else 0
    rows = []
    for width, normal, redline in zip(palette.widths, palette.normal, palette.redline):
        normal_count = max(0, width - prefix)
        rows.append(bytes((redline << 4 | _REDLINE_MODE,)) * prefix
                    + bytes((normal << 4 | _NORMAL_MODE,)) * normal_count
                    + _OFF * (_COLUMN_COUNT - prefix - normal_count))
    return b"".join(rows)


@dataclass(frozen=True)
class RevMatrix:
    """What the matrix itself reveals; ``None`` marks a value the bytes do not show."""

    prefix: int | None                 # redline cells per row, the same on every row
    normal: tuple[int | None, ...]     # normal colour per LED (hidden when the LED is off or only flashes)
    redline: tuple[int | None, ...]    # redline colour per LED (hidden while the redline is off)
    widths: tuple[int | None, ...]     # stages in which the LED lights
    canonical: bool                    # every row follows the canonical layout and effect bits


def _parse_row(row: bytes):
    """Return (flash count, flash byte, normal count, normal byte) or None for an irregular row."""
    flash = 0
    while flash < len(row) and row[flash] & 0x08:
        flash += 1
    lit = row[flash:].rstrip(_OFF)
    if any(value & 0x08 for value in lit) or (lit and lit != lit[:1] * len(lit)):
        return None
    if row[:flash] != row[:1] * flash:
        return None
    return flash, row[0] if flash else None, len(lit), lit[0] if lit else None


def decode_matrix(matrix: bytes) -> RevMatrix:
    if (not isinstance(matrix, (bytes, bytearray)) or not matrix or len(matrix) % _COLUMN_COUNT
            or len(matrix) > _MAX_LEDS * _COLUMN_COUNT):
        raise ValueError("Expected the 90 GTS RPM matrix bytes")
    normal, redline, widths, prefixes = [], [], [], set()
    canonical = True
    for start in range(0, len(matrix), _COLUMN_COUNT):
        parsed = _parse_row(bytes(matrix[start:start + _COLUMN_COUNT]))
        if parsed is None:
            canonical = False
            normal.append(None)
            redline.append(None)
            widths.append(None)
            continue
        flash, flash_byte, count, normal_byte = parsed
        prefixes.add(flash)
        normal.append(normal_byte >> 4 if count else None)
        redline.append(flash_byte >> 4 if flash else None)
        widths.append(flash + count if count else None)
        if (flash and flash_byte & 0x0F != _REDLINE_MODE) or (count and normal_byte & 0x0F != _NORMAL_MODE):
            canonical = False
    prefix = prefixes.pop() if len(prefixes) == 1 else None
    if prefix is None:
        canonical = False
    return RevMatrix(prefix, tuple(normal), tuple(redline), tuple(widths), canonical)


def recolor_matrix(matrix: bytes, normal: tuple[int | None, ...], redline: tuple[int | None, ...]) -> bytes:
    """Change only the colour nibble of each LED's normal or redline cells; keep flash and effect bits."""
    updated = bytearray(matrix)
    if len(normal) != len(matrix) // _COLUMN_COUNT or len(redline) != len(normal):
        raise ValueError("The RPM colours do not match the matrix size")
    for led in range(len(normal)):
        start = led * _COLUMN_COUNT
        parsed = _parse_row(bytes(matrix[start:start + _COLUMN_COUNT]))
        for colors, flashing in ((normal, False), (redline, True)):
            color = colors[led]
            if color is None:
                continue
            if parsed is None or not 1 <= color <= 9:
                raise ValueError(f"The colour of GTS RPM LED {led + 1} cannot be changed in this matrix")
            flash, _, count, _ = parsed
            cells = range(start, start + flash) if flashing else range(start + flash, start + flash + count)
            if not cells:
                raise ValueError(f"GTS RPM LED {led + 1} has no {'redline' if flashing else 'normal'} cells")
            for offset in cells:
                updated[offset] = color << 4 | updated[offset] & 0x0F
    return bytes(updated)


def palette_from_pair(active: bytes, inactive: bytes) -> RpmPalette:
    """Recover an enabled palette from matched redline-on and redline-off reports."""
    if any(not isinstance(report, bytes) or len(report) != _REPORT_SIZE or report[0] != _REPORT_ID
           for report in (active, inactive)):
        raise ValueError("Expected two complete GTS lighting profile reports")
    if active[:_MATRIX.start] != inactive[:_MATRIX.start] or active[_MATRIX.stop:] != inactive[_MATRIX.stop:]:
        raise ValueError("The GTS lighting reports differ outside the RPM matrix")

    widths = []
    normal = []
    redline = []
    for start in range(_MATRIX.start, _MATRIX.stop, _COLUMN_COUNT):
        row = inactive[start:start + _COLUMN_COUNT].rstrip(_OFF)
        if not row or row != row[:1] * len(row) or row[0] & 0x0F != _NORMAL_MODE:
            raise ValueError("The redline-off report must reveal every normal RPM color and row width")
        widths.append(len(row))
        normal.append(row[0] >> 4)
        redline.append(active[start] >> 4)

    palette = RpmPalette(tuple(widths), tuple(normal), tuple(redline), True, active[_REDLINE_THRESHOLD])
    if render_matrix(palette, tuple(active[_STAGE_THRESHOLDS])) != active[_MATRIX]:
        raise ValueError("The redline-on report does not match the supported RPM matrix format")
    return palette
