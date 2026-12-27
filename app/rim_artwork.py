"""Rim drawings stored as data, one ``rim_art_<registry key>.py`` module per rim.

Each module holds only an ``ARTWORK`` literal: HIDRelay's own vector outline,
the RPM light strip and display rectangles, and the rim's controls with their
position, size, label and the base input codes each action fires in the factory
layout. The outline is either simple polygons (ring, plate, left grips mirrored
for the right side) or a list of ``shapes`` drawn in order: hand-authored SVG-style
paths (M/L/H/V/C/Q/Z, absolute or relative; inner sub-paths cut holes), ellipses
and rounded rectangles, each filled with one of HIDRelay's palette roles and
optionally mirrored about the centre line.
Correct a drawing by editing the numbers in its module. Plain modules (not a
data directory) keep the files inside what app updates accept.
"""

import ast
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import device_registry as registry

ARTWORK_DIR = Path(__file__).parent
KINDS = frozenset(("button", "rotary", "thumb_wheel", "seven_way", "knob", "lever", "paddle", "clutch"))
# Codes a clutch only sends in its optional button mode; not counted as rim digital inputs.
OPTIONAL_ACTIONS = frozenset(("button mode",))
# Palette roles a shape may use; rim_drawing.py maps them to its colours.
FILLS = frozenset(("ring", "plate", "mark", "led", "none"))
PENS = frozenset(("outline", "ring", "plate", "none"))
_TOKEN = re.compile(r"[MLHVCQZmlhvcqz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "Q": 4, "Z": 0}


def parse_path(text):
    """SVG-style path text -> absolute ops ``(("M", x, y), ("L", x, y), ("C", ...), ("Q", ...), ("Z",))``."""
    tokens = _TOKEN.findall(text)
    if "".join(tokens).replace(" ", "") != re.sub(r"[\s,]+", "", text):
        raise ValueError(f"unsupported path syntax in {text[:40]!r}")
    ops, index, command = [], 0, None
    x = y = start_x = start_y = 0.0
    while index < len(tokens):
        if tokens[index].isalpha():
            command = tokens[index]
            index += 1
        elif command is None:
            raise ValueError("path must start with a command")
        upper, relative = command.upper(), command.islower()
        count = _ARGS[upper]
        chunk = tokens[index:index + count]
        if len(chunk) != count or any(t.isalpha() for t in chunk):
            raise ValueError(f"command {command} needs {count} numbers")
        args = [float(t) for t in chunk]
        index += count
        if upper == "Z":
            ops.append(("Z",))
            x, y = start_x, start_y
            command = None          # numbers straight after Z are an error
            continue
        if upper == "H":
            args = [args[0] + (x if relative else 0), y]
        elif upper == "V":
            args = [x, args[0] + (y if relative else 0)]
        elif relative:
            args = [value + (x if i % 2 == 0 else y) for i, value in enumerate(args)]
        op = "L" if upper in "HV" else upper
        ops.append((op, *args))
        x, y = args[-2], args[-1]
        if upper == "M":
            start_x, start_y = x, y
            command = "l" if relative else "L"   # later pairs continue as lines
    return tuple(ops)


def path_points(ops, steps=12):
    """Points along a parsed path (curves sampled), for bounds."""
    points, x, y = [], 0.0, 0.0
    for op in ops:
        if op[0] == "C":
            x1, y1, x2, y2, x3, y3 = op[1:]
            for i in range(1, steps + 1):
                t = i / steps
                u = 1 - t
                points.append((u**3 * x + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t**3 * x3,
                               u**3 * y + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t**3 * y3))
        elif op[0] == "Q":
            x1, y1, x2, y2 = op[1:]
            for i in range(1, steps + 1):
                t = i / steps
                u = 1 - t
                points.append((u * u * x + 2 * u * t * x1 + t * t * x2, u * u * y + 2 * u * t * y1 + t * t * y2))
        elif op[0] in "ML":
            points.append(op[1:])
        if op[0] != "Z":
            x, y = points[-1] if points else (x, y)
    return points


@dataclass(frozen=True)
class Shape:
    kind: str             # "path", "ellipse" (cx, cy, rx, ry) or "rect" (x, y, w, h, radius)
    data: tuple           # parsed path ops or the numbers above
    fill: str = "plate"
    pen: str = "outline"
    mirror: bool = False  # also draw the copy mirrored about the centre line

    def points(self):
        if self.kind == "path":
            return path_points(self.data)
        if self.kind == "ellipse":
            cx, cy, rx, ry = self.data
            return [(cx - rx, cy - ry), (cx + rx, cy + ry)]
        x, y, w, h = self.data[:4]
        return [(x, y), (x + w, y + h)]


def _shape(key, item):
    fill, pen = item.get("fill", "plate"), item.get("pen", "outline")
    if fill not in FILLS or pen not in PENS:
        raise ValueError(f"{key}: unknown shape fill {fill!r} or pen {pen!r}")
    if "path" in item:
        kind, data = "path", parse_path(item["path"])
    elif "ellipse" in item:
        kind, data = "ellipse", tuple(float(v) for v in item["ellipse"])
        if len(data) == 3:
            data += data[2:]
    elif "rect" in item:
        kind, data = "rect", tuple(float(v) for v in item["rect"])
        if len(data) == 4:
            data += (0.0,)
    else:
        raise ValueError(f"{key}: shape needs a path, ellipse or rect")
    return Shape(kind, data, fill, pen, bool(item.get("mirror")))


@dataclass(frozen=True)
class Control:
    id: str
    kind: str
    label: str
    x: float
    y: float
    codes: tuple          # ((action, input code), ...)
    r: float = 0.0        # round controls
    w: float = 0.0        # rectangular controls
    h: float = 0.0
    rear: bool = False
    light: str | None = None   # lighting button name (GTS B1-B7)

    @property
    def round(self):
        return self.r > 0

    def action_for(self, code):
        return next((action for action, value in self.codes if value == code), None)


@dataclass(frozen=True)
class Artwork:
    key: str
    name: str
    plate: tuple = ()
    grips: tuple = ()
    ring: tuple | None = None     # (cx, cy, outer radius, inner radius)
    circle: tuple | None = None   # (cx, cy, radius) decorative centre
    rpm: tuple | None = None      # (x, y, w, h, LED count)
    display: tuple | None = None  # (x, y, w, h)
    controls: tuple = ()
    shapes: tuple = ()            # Shape outlines drawn in order (replace ring/plate/grips)
    centre: float | None = None   # mirror line; defaults to the plate's centre

    def bounds(self):
        xs, ys = [], []
        axis = self.axis()
        outline = self.plate + tuple(p for grip in self.grips for p in grip)
        outline += tuple(p for shape in self.shapes for p in shape.points())
        for x, y in outline:
            xs += [x, 2 * axis - x]
            ys.append(y)
        if self.ring:
            cx, cy, outer, _ = self.ring
            xs += [cx - outer, cx + outer]
            ys += [cy - outer, cy + outer]
        for c in self.controls:
            half_w, half_h = (c.r, c.r) if c.round else (c.w / 2, c.h / 2)
            xs += [c.x - half_w, c.x + half_w]
            ys += [c.y - half_h, c.y + half_h]
        return min(xs), min(ys), max(xs), max(ys)

    def axis(self):
        """Grips are stored for the left side and mirrored about the plate's centre line."""
        if self.centre is not None:
            return self.centre
        xs = [x for x, _ in self.plate]
        return (min(xs) + max(xs)) / 2

    def input_codes(self, *, optional=False):
        return [code for c in self.controls for action, code in c.codes
                if optional or action not in OPTIONAL_ACTIONS]

    def control_for_code(self, code):
        return next((c for c in self.controls if c.action_for(code)), None)

    def lights(self):
        return {c.light: c for c in self.controls if c.light}


def _read_data(path):
    """Evaluate the module's ARTWORK literal without running any code."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and [t.id for t in node.targets if isinstance(t, ast.Name)] == ["ARTWORK"]:
            return ast.literal_eval(node.value)
    raise ValueError(f"{path.name} has no ARTWORK literal")


def _points(value):
    return tuple(tuple(point) for point in value)


@lru_cache(maxsize=None)
def load(key: str) -> Artwork:
    data = _read_data(ARTWORK_DIR / f"rim_art_{key}.py")
    controls = []
    for item in data["controls"]:
        if item["kind"] not in KINDS:
            raise ValueError(f"{key}: unknown control kind {item['kind']!r}")
        controls.append(Control(
            item["id"], item["kind"], item["label"], float(item["x"]), float(item["y"]),
            tuple((action, int(code)) for action, code in item["codes"]),
            float(item.get("r", 0)), float(item.get("w", 0)), float(item.get("h", 0)),
            bool(item.get("rear")), item.get("light"),
        ))
    return Artwork(
        key, registry.RIMS_BY_KEY[key].name, _points(data.get("plate", ())),
        tuple(_points(grip) for grip in data.get("grips", ())),
        tuple(data["ring"]) if data.get("ring") else None,
        tuple(data["circle"]) if data.get("circle") else None,
        tuple(data["rpm"]) if data.get("rpm") else None,
        tuple(data["display"]) if data.get("display") else None,
        tuple(controls),
        tuple(_shape(key, item) for item in data.get("shapes", ())),
        float(data["centre"]) if data.get("centre") is not None else None,
    )


def for_rim(rim) -> Artwork | None:
    """The drawing for a registry ``RimFamily``, or None when none is stored."""
    try:
        return load(rim.key)
    except FileNotFoundError:
        return None
