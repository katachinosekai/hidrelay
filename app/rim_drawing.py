"""Draw a rim from its artwork data and light up its controls as inputs arrive.

The look follows HIDRelay's original GTS diagram: a dark ring, a slate hub
plate with a thin outline, and round light markers that turn blue while
pressed. Lighting buttons and RPM lights can also show their colours and
be selected.
"""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QToolButton, QWidget

SWATCH_COLORS = {
    "Red": "#e53935",
    "Orange": "#fb8c00",
    "Yellow": "#fdd835",
    "Green": "#43a047",
    "Blue": "#1e88e5",
    "Cyan": "#00acc1",
    "Purple": "#8e4bcc",
    "White": "#ffffff",
    "Off": "#202124",
}
RING = "#333d49"
OUTLINE = "#758293"
PLATE = "#3c4856"
TOP_MARK = "#e26d62"
LED_DOT = "#91aec9"
FOCUS = "#71baf1"
_BASE = "border: 1px solid #72849a; background: #f4f7fb; color: #182431;"
_PRESSED = "border: 2px solid #f4f7fb; background: #28568a; color: white;"
_DISABLED = "border: 1px solid #8794a2; background: #3c4856; color: #ccd7e2;"
_SELECTED_BORDER = f"border: 2px solid {FOCUS};"
# Palette roles used by artwork shapes (see rim_artwork.FILLS and PENS).
_ROLE_COLORS = {"ring": RING, "plate": PLATE, "mark": TOP_MARK, "led": LED_DOT, "outline": OUTLINE}
_CAPTION = 18
_MARGIN = 4.0
_MIN_MARKER = 14


def _short_text(control):
    if control.light:
        return control.light[1:]
    if control.kind == "button" and control.codes:
        return str(control.codes[0][1])
    return "+" if control.kind == "seven_way" else ""


class RimDrawing(QWidget):
    button_selected = Signal(str)
    led_selected = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(320, 240)
        self.setAccessibleName("Rim seen from the driver's seat")
        self.artworks = []           # [(Artwork, caption or None)]
        self.controls = {}           # (artwork key, control id) -> marker
        self.markers = {}            # lighting button name -> marker
        self.led_markers = []
        self._control_data = {}      # marker key -> Control
        self._pressed = {}           # marker key -> tuple of pressed actions
        self._selected = None
        self._selectable = frozenset()
        self._colors = {}
        self._effects = {}
        self._leds = []
        self._selected_led = None
        self._show_rpm = True
        self._show_display = True
        self._inputs = frozenset()
        self._layout = []            # per artwork: (scale, offset QPointF, caption rect)

    def sizeHint(self):
        return QSize(460, 330)

    # -- content ------------------------------------------------------------
    def set_artworks(self, artworks, *, rpm=True, display=True):
        """Show one artwork, or several side by side as ``[(artwork, caption)]``."""
        artworks = [(a, None) if not isinstance(a, tuple) else a for a in artworks]
        keys = [(a.key, caption) for a, caption in artworks]
        if keys == [(a.key, c) for a, c in self.artworks] and (rpm, display) == (self._show_rpm, self._show_display):
            return
        for marker in (*self.controls.values(), *self.led_markers):
            marker.hide()
            marker.deleteLater()
        self.artworks = artworks
        self._show_rpm, self._show_display = rpm, display
        self.controls, self.markers, self._control_data, self._pressed = {}, {}, {}, {}
        self.led_markers = []
        single = len(artworks) == 1
        for artwork, _ in artworks:
            for control in artwork.controls:
                key = (artwork.key, control.id)
                marker = QToolButton(self)
                marker.setText(_short_text(control))
                marker.setAccessibleName(control.label)
                marker.setToolTip(control.label)
                if control.light and single:
                    marker.setCheckable(True)
                    marker.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                    marker.clicked.connect(lambda checked=False, name=control.light: self.button_selected.emit(name))
                    self.markers[control.light] = marker
                else:
                    marker.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                self.controls[key] = marker
                self._control_data[key] = control
                marker.show()
            if single and rpm and artwork.rpm and artwork.lights():
                for index in range(int(artwork.rpm[4])):
                    led = QToolButton(self)
                    led.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                    led.clicked.connect(lambda checked=False, i=index: self.led_selected.emit(i))
                    self.led_markers.append(led)
                    led.show()
        self._leds = self._leds[:len(self.led_markers)]
        self._leds += [(None, False)] * (len(self.led_markers) - len(self._leds))
        self.setAccessibleName(" and ".join(f"{a.name} rim" for a, _ in artworks) + " seen from the driver's seat")
        self.show_selection(self._selected, self._selectable)
        self.show_pressed(self._inputs, force=True)
        self._restyle_leds()
        self._place()
        self.update()

    # -- state --------------------------------------------------------------
    def show_selection(self, selected, selectable):
        self._selected, self._selectable = selected, frozenset(selectable)
        for name, marker in self.markers.items():
            marker.setEnabled(name in self._selectable)
            marker.setChecked(name == selected)
        for key in self.controls:
            self._restyle(key)

    def show_pressed(self, inputs, *, force=False):
        inputs = frozenset(inputs)
        if inputs == self._inputs and not force:
            return
        self._inputs = inputs
        for key, control in self._control_data.items():
            actions = tuple(action for action, code in control.codes if code in inputs)
            if force or actions != self._pressed.get(key, ()):
                self._pressed[key] = actions
                self._restyle(key)
        self.update()

    def pressed_buttons(self):
        """Lighting button names currently pressed."""
        return {self._control_data[k].light for k, a in self._pressed.items() if a and self._control_data[k].light}

    def pressed_controls(self):
        """[(artwork, Control, actions)] for every drawn control with a pressed input, in drawing order."""
        artworks = {artwork.key: artwork for artwork, _ in self.artworks}
        return [(artworks[k[0]], self._control_data[k], a) for k, a in self._pressed.items() if a]

    def mapped_inputs(self):
        return {code for c in self._control_data.values() for _, code in c.codes}

    def show_button_lighting(self, settings):
        colors = {b: s.color for b, s in settings.items()}
        effects = {b: s.effect for b, s in settings.items()}
        if (colors, effects) != (self._colors, self._effects):
            self._colors, self._effects = colors, effects
            for key in self.controls:
                self._restyle(key)
            self.update()

    def button_color(self, button):
        return self._colors.get(button)

    def show_rpm_leds(self, leds):
        leds = list(leds)[:len(self.led_markers)]
        leds += [(None, False)] * (len(self.led_markers) - len(leds))
        if leds != self._leds:
            self._leds = leds
            self._restyle_leds()

    def rpm_leds(self):
        return list(self._leds)

    def show_led_selection(self, index):
        self._selected_led = index
        self._restyle_leds()

    # -- styling ------------------------------------------------------------
    def _restyle(self, key):
        control, marker = self._control_data[key], self.controls[key]
        pressed = self._pressed.get(key, ())
        if pressed:
            style = _PRESSED
        elif control.light and control.light in self.markers and not marker.isEnabled():
            style = _DISABLED
        else:
            style = _BASE
        if control.light and control.light == self._selected and control.light in self.markers and not pressed:
            style += _SELECTED_BORDER
        radius = marker.width() // 2 if control.round else 3
        marker.setStyleSheet(f"QToolButton {{ border-radius: {radius}px; {style} }}"
                             f"QToolButton:focus {{ border: 2px solid {FOCUS}; }}")
        details = []
        color = self._colors.get(control.light) if control.light else None
        if color:
            details.append(f"{color}, {self._effects.get(control.light) or 'no effect'}")
        if pressed:
            details.append("pressed " + ", ".join(pressed))
        marker.setAccessibleDescription("; ".join(details))
        marker.setToolTip(": ".join([control.label, *details]))

    def _restyle_leds(self):
        for index, (led, (color, lit)) in enumerate(zip(self.led_markers, self._leds)):
            if color is None:
                fill, edge, state = LED_DOT, LED_DOT, "colour unknown"
            elif lit:
                fill, edge, state = color, color, "lit"
            else:
                fill, edge, state = RING, color, "off"
            border = f"2px solid {FOCUS}" if index == self._selected_led else f"1px solid {edge}"
            led.setStyleSheet(f"QToolButton {{ border-radius: {led.width() // 2}px; border: {border};"
                              f" background: {fill}; }}"
                              f"QToolButton:focus {{ border: 2px solid {FOCUS}; }}")
            name = f"RPM light {index + 1}"
            led.setAccessibleName(name)
            led.setAccessibleDescription(state)
            led.setToolTip(f"{name}: {state}")

    # -- geometry -----------------------------------------------------------
    def _compute_layout(self):
        self._layout = []
        count = max(1, len(self.artworks))
        captions = any(caption for _, caption in self.artworks)
        width = self.width() / count
        height = self.height() - (_CAPTION if captions else 0)
        for index, (artwork, _) in enumerate(self.artworks):
            x0, y0, x1, y1 = artwork.bounds()
            x0, y0, x1, y1 = x0 - _MARGIN, y0 - _MARGIN, x1 + _MARGIN, y1 + _MARGIN
            scale = min(width / (x1 - x0), height / (y1 - y0))
            offset = QPointF(index * width + (width - (x1 - x0) * scale) / 2 - x0 * scale,
                             (height - (y1 - y0) * scale) / 2 - y0 * scale)
            caption = QRectF(index * width, height, width, _CAPTION)
            self._layout.append((scale, offset, caption))

    def _map(self, index, x, y):
        scale, offset, _ = self._layout[index]
        return offset + QPointF(x, y) * scale

    def marker_center(self, key):
        index = next(i for i, (a, _) in enumerate(self.artworks) if a.key == key[0])
        control = self._control_data[key]
        return self._map(index, control.x, control.y)

    def _place(self):
        self._compute_layout()
        for key, marker in self.controls.items():
            index = next(i for i, (a, _) in enumerate(self.artworks) if a.key == key[0])
            control, scale = self._control_data[key], self._layout[index][0]
            if control.round:
                size = max(_MIN_MARKER, round(2 * control.r * scale))
                marker.setFixedSize(size, size)
            else:
                marker.setFixedSize(max(8, round(control.w * scale)), max(8, round(control.h * scale)))
            center = self._map(index, control.x, control.y)
            marker.move(round(center.x() - marker.width() / 2), round(center.y() - marker.height() / 2))
            self._restyle(key)
        if self.led_markers:
            artwork = self.artworks[0][0]
            x, y, w, h, count = artwork.rpm
            scale = self._layout[0][0]
            size = max(6, round(min(w / count, h) * 0.7 * scale))
            for index, led in enumerate(self.led_markers):
                center = self._map(0, x + w * (index + 0.5) / count, y + h / 2)
                led.setFixedSize(size, size)
                led.move(round(center.x() - size / 2), round(center.y() - size / 2))
            self._restyle_leds()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def paintEvent(self, event):
        if not self._layout:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for index, (artwork, caption) in enumerate(self.artworks):
            scale, offset, caption_rect = self._layout[index]
            painter.save()
            painter.translate(offset)
            painter.scale(scale, scale)
            outline = QPen(QColor(OUTLINE), 1 / scale)
            if artwork.shapes:
                _draw_shapes(painter, artwork, scale)
            if artwork.ring and not artwork.shapes:
                cx, cy, outer, inner = artwork.ring
                middle = (outer + inner) / 2
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(RING), outer - inner))
                painter.drawEllipse(QPointF(cx, cy), middle, middle)
                painter.setPen(outline)
                painter.drawEllipse(QPointF(cx, cy), outer, outer)
                painter.drawEllipse(QPointF(cx, cy), inner, inner)
            painter.setPen(outline)
            painter.setBrush(QColor(PLATE))
            for grip in () if artwork.shapes else artwork.grips:
                painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in grip]))
                painter.drawPolygon(QPolygonF([QPointF(2 * artwork.axis() - x, y) for x, y in grip]))
            if artwork.plate and not artwork.shapes:
                painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in artwork.plate]))
            if artwork.ring and not artwork.shapes:
                cx, cy, outer, inner = artwork.ring
                width = (outer - inner) * 0.5
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(TOP_MARK))
                painter.drawRoundedRect(QRectF(cx - width / 2, cy - outer + 1, width, outer - inner - 1),
                                        width / 4, width / 4)
            painter.setPen(outline)
            painter.setBrush(QColor(RING))
            if artwork.circle:
                cx, cy, radius = artwork.circle
                painter.drawEllipse(QPointF(cx, cy), radius, radius)
            if artwork.display and self._show_display:
                x, y, w, h = artwork.display
                painter.drawRoundedRect(QRectF(x, y, w, h), 3, 3)
            if artwork.rpm and self._show_rpm:
                x, y, w, h, count = artwork.rpm
                painter.drawRoundedRect(QRectF(x, y, w, h), h / 2, h / 2)
                if not self.led_markers or len(self.artworks) > 1:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(LED_DOT))
                    dot = min(w / count, h) * 0.22
                    for led in range(int(count)):
                        painter.drawEllipse(QPointF(x + w * (led + 0.5) / count, y + h / 2), dot, dot)
            painter.restore()
            if caption:
                painter.setPen(self.palette().windowText().color())
                painter.drawText(caption_rect, Qt.AlignmentFlag.AlignCenter, caption)
        # Saved lighting colours as a ring around each lighting button.
        for key, control in self._control_data.items():
            color = SWATCH_COLORS.get(self._colors.get(control.light)) if control.light in self.markers else None
            if color:
                marker = self.controls[key]
                painter.setPen(QPen(QColor(color), 3))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QPointF(marker.geometry().center()) + QPointF(0.5, 0.5),
                                    marker.width() / 2 + 2.5, marker.width() / 2 + 2.5)


def _shape_path(shape):
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)     # inner sub-paths are cut-outs
    if shape.kind == "ellipse":
        cx, cy, rx, ry = shape.data
        path.addEllipse(QPointF(cx, cy), rx, ry)
    elif shape.kind == "rect":
        x, y, w, h, radius = shape.data
        path.addRoundedRect(QRectF(x, y, w, h), radius, radius)
    else:
        for op, *args in shape.data:
            if op == "M":
                path.moveTo(*args)
            elif op == "L":
                path.lineTo(*args)
            elif op == "C":
                path.cubicTo(*args)
            elif op == "Q":
                path.quadTo(*args)
            else:
                path.closeSubpath()
    return path


def _draw_shapes(painter, artwork, scale):
    """Hand-authored outline shapes in drawing order, mirrored copies included."""
    mirror = QTransform(-1, 0, 0, 1, 2 * artwork.axis(), 0)
    for shape in artwork.shapes:
        path = _shape_path(shape)
        painter.setPen(Qt.PenStyle.NoPen if shape.pen == "none"
                       else QPen(QColor(_ROLE_COLORS[shape.pen]), 1 / scale))
        painter.setBrush(Qt.BrushStyle.NoBrush if shape.fill == "none" else QColor(_ROLE_COLORS[shape.fill]))
        painter.drawPath(path)
        if shape.mirror:
            painter.drawPath(mirror.map(path))
