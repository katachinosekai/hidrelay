"""The Lighting tab: the mounted rim drawn live, with its lighting controls beside it.

Reading the wheel's input reports is strictly read-only. Lighting reads and
writes stay behind the rim guard in gts_lighting; this widget sizes the editors
from the mounted rim's rim_lighting entry (tier A), and for tier B/C rims hides
them and offers a rim capture instead.
"""

import os

from PySide6.QtCore import QObject, QSocketNotifier, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QVBoxLayout, QWidget,
)

import device_registry as registry
import rim_artwork
import rim_capture
import rim_detection
import rim_lighting
from gts_lighting_widget import GtsLightingWidget
from rim_capture_dialog import CaptureDialog
from rim_detection import RimTracker

GTS_NAME = registry.RIMS_BY_KEY["gts"].name
_EDITABLE_NAMES = [rim.family for rim in rim_lighting.RIMS.values() if rim.lighting_editable]
LIGHTING_RIM = (f"Lighting control is available for the {', '.join(_EDITABLE_NAMES[:-1])} "
                f"and {_EDITABLE_NAMES[-1]} rims.")
CAPTURE_NEEDED = "Lighting control needs a capture from this rim."
REV_LIGHTS_SHOWN = "Rev lights: shown in the drawing only."
CONFIRM_PROMPT = ("Confirmation pending: press N (button 2) for GT1 or button 7 for GT4, "
                  "with no other button held.")
_RIMS_BY_NAME = {rim.name: rim for rim in registry.RIMS}
_CELL = "QLabel {{ border-radius: 4px; {} }}"
_CELL_BASE = "border: 1px solid #72849a; background: #f4f7fb; color: #182431;"
_CELL_PRESSED = "border: 2px solid #f4f7fb; background: #28568a; color: white;"
_FALLBACK_INPUTS = 32


class HidrawInput(QObject):
    """Read input reports from a hidraw node without ever writing to it."""

    report = Signal(bytes)
    lost = Signal()

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            self.node = rim_detection.node_identity(self.fd)
        except OSError:
            os.close(self.fd)
            raise
        self._notifier = QSocketNotifier(self.fd, QSocketNotifier.Type.Read, self)
        self._notifier.activated.connect(self._ready)

    @Slot()
    def _ready(self):
        try:
            while True:
                data = os.read(self.fd, 64)
                if not data:
                    break
                if data[0] == rim_detection.REPORT_ID:
                    self.report.emit(data)
        except BlockingIOError:
            pass
        except OSError:
            self.close()
            self.lost.emit()

    def close(self):
        if self.fd >= 0:
            self._notifier.setEnabled(False)
            os.close(self.fd)
            self.fd = -1


open_wheel_input = rim_detection.find_wheel_input
RECONNECT_RETRY_MS = 2000


class InputGrid(QWidget):
    """Fallback for unrecognized rims: numbered input cells that light up when pressed."""

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Inputs of an unrecognized rim")
        self._grid = QGridLayout(self)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.cells = {}
        self.set_count(_FALLBACK_INPUTS)

    def set_count(self, count):
        for cell in self.cells.values():
            cell.deleteLater()
        self.cells = {}
        for code in range(1, count + 1):
            cell = QLabel(str(code), alignment=Qt.AlignmentFlag.AlignCenter)
            cell.setFixedSize(30, 24)
            cell.setAccessibleName(f"Input {code}")
            cell.setStyleSheet(_CELL.format(_CELL_BASE))
            self._grid.addWidget(cell, (code - 1) // 8, (code - 1) % 8)
            self.cells[code] = cell

    def show_pressed(self, inputs):
        if inputs and max(inputs) > len(self.cells):
            self.set_count(min(rim_detection.BUTTON_COUNT, (max(inputs) + 7) // 8 * 8))
        for code, cell in self.cells.items():
            cell.setStyleSheet(_CELL.format(_CELL_PRESSED if code in inputs else _CELL_BASE))

    def pressed_inputs(self):
        return {code for code, cell in self.cells.items() if "#28568a" in cell.styleSheet()}


def _capabilities(layout):
    parts = []
    for count, one, many in ((layout.buttons, "button", "buttons"), (layout.rotaries, "rotary", "rotaries"),
                             (layout.thumb_wheels, "thumb wheel", "thumb wheels"),
                             (layout.seven_way, "7-way switch", "7-way switches"),
                             (layout.push_knobs, "push knob", "push knobs"),
                             (layout.shift_paddles, "shift paddle", "shift paddles"),
                             (layout.clutch_paddles, "clutch paddle", "clutch paddles")):
        if count:
            parts.append(f"{count} {one if count == 1 else many}")
    extras = [name for flag, name in ((layout.rpm_lights, "RPM lights"), (layout.display, "display")) if flag]
    return ", ".join(parts) + (f"; {' and '.join(extras)}" if extras else "") + "."


class RimWidget(QWidget):
    """The Lighting tab. Follows the rim selector in every input report, with no restart."""

    def __init__(self, confirmations_path=None):
        super().__init__()
        self._confirmations_path = confirmations_path
        self.tracker = RimTracker(None, confirmations_path)
        self.state = None
        self._input = None
        self._closing = False
        self._unavailable = None
        self.rims = ()                 # registry rims shown (two while GT1/GT4 is pending)
        self.capture_consent = None    # rim_capture.ConsentStore, created on first use
        self.capture_offers = False    # the app turns on the one-time offer; tests leave it off
        self._offered = set()          # rim models already offered (or declined) this session
        self._last_input = b""
        self.capture_outcome = None

        self.lighting = GtsLightingWidget(embedded=True)
        self.lighting.setParent(self)      # its parts are laid out below; the widget itself stays hidden
        self.lighting.hide()
        # A failed profile check (read-only) offers the same share dialog as the header button.
        self.lighting.capture_requested.connect(lambda _capture: self.share_capture())
        self.entry = None                  # rim_lighting entry of the single mounted rim, if any
        self.busy_changed = self.lighting.busy_changed
        self.diagram = self.lighting.wheel_map

        self.rim_label = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.rim_label.setAccessibleName("Mounted rim")
        font = self.rim_label.font()
        font.setBold(True)
        self.rim_label.setFont(font)
        self.forget_button = QPushButton("Forget rim confirmation")
        self.forget_button.clicked.connect(self.forget_confirmation)
        self.forget_button.setEnabled(False)
        self.capture_button = QPushButton("Share rim capture…")
        self.capture_button.setToolTip("Preview a capture of this rim's profile and choose whether to share it.")
        self.capture_button.clicked.connect(self.share_capture)
        self.capture_button.setEnabled(False)
        self.hint = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.hint.setAccessibleName("Rim confirmation")
        self.capabilities = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.capabilities.setAccessibleName("Rim controls")
        note = QLabel("Presses light up on the drawing as you use the wheel. Showing them never writes "
                      "to the wheel.", wordWrap=True)

        self.input_grid = InputGrid()
        self.placeholder = QLabel(alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        self.view = QStackedWidget()
        for page in (self.diagram, self.input_grid, self.placeholder):
            self.view.addWidget(page)
        self.pressed = QLabel("Pressed: none", textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.pressed.setAccessibleName("Pressed controls")
        self.display_label = QLabel("Display: this rim has a display. HIDRelay has no display settings yet.",
                                    wordWrap=True)
        # Rev lights of rims without an editable table are only drawn.
        self.rev_lights_label = QLabel(REV_LIGHTS_SHOWN, wordWrap=True)
        self.rev_lights_label.hide()
        # Tier B/C rims, and display-only parts (the FX logo): ask for a capture.
        self.capture_note = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.capture_note.setAccessibleName("Lighting capture needed")
        self.capture_note.hide()
        self.capture_note_button = QPushButton("Share rim capture…")
        self.capture_note_button.setToolTip("Preview a capture of this rim's profile and choose whether to share it.")
        self.capture_note_button.clicked.connect(self.share_capture)
        self.capture_note_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.capture_note_button.hide()
        capture_row = QHBoxLayout()
        capture_row.addWidget(self.capture_note, 1)
        capture_row.addWidget(self.capture_note_button, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        header = QHBoxLayout()
        header.addWidget(self.rim_label, 1)
        header.addWidget(self.capture_button)
        header.addWidget(self.forget_button)

        left = QVBoxLayout()
        left.addWidget(self.view, 1)
        left.addWidget(self.pressed)
        right = QVBoxLayout()
        right.addWidget(self.lighting.rim_note)
        right.addLayout(capture_row)
        for item in (self.rev_lights_label, self.display_label, self.lighting.rim_group, self.lighting.button_group):
            right.addWidget(item)
        right.addStretch()
        top = QHBoxLayout()
        top.addLayout(left, 3)
        top.addLayout(right, 2)

        body = QWidget()
        sections = QVBoxLayout(body)
        sections.addLayout(top)
        for item in (self.lighting.stage_group, self.lighting.redline_group, self.lighting.rpm_constraint):
            sections.addWidget(item)
        sections.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        for item in (self.hint, self.capabilities, note):
            layout.addWidget(item)
        layout.addWidget(scroll, 1)
        for item in (self.lighting.actions_row, self.lighting.unavailable_note, self.lighting.status):
            layout.addWidget(item)
        self._apply_rim()

    # -- input source -------------------------------------------------------
    def set_serial(self, serial):
        if serial != self.tracker.serial:
            self.tracker = RimTracker(serial, self._confirmations_path)
            rim_detection.set_live_state(None)

    def start_monitor(self):
        """Start reading input; it keeps running so the write guard stays informed."""
        if self._input is None:
            try:
                path, serial = open_wheel_input()
                self.set_serial(serial)
                self._input = HidrawInput(path, self)
                self._input.report.connect(self.feed_report)
                self._input.lost.connect(self.input_lost)
                self._unavailable = None
            except (OSError, ValueError) as error:
                self._unavailable = str(error) or type(error).__name__
            self._apply_rim()

    def stop_monitor(self):
        if self._input is not None:
            self._input.close()
            self._input.deleteLater()
            self._input = None
        # Nobody is watching the wheel any more, so the rim seen so far can go stale.
        rim_detection.set_live_state(None)

    def _live_node(self):
        return self._input.node if self._input is not None else None

    @Slot()
    def input_lost(self):
        """The wheel went away: forget the rim and any lighting read, then look for the wheel again.

        The next write re-detects the rim from fresh input, so a different rim after a replug is never
        judged by the old rim's state.
        """
        self.stop_monitor()
        self.tracker = RimTracker(self.tracker.serial, self._confirmations_path)
        self.state = None
        self._last_input = b""
        rim_detection.set_live_state(None)
        self._unavailable = "the wheel disconnected"
        self.lighting.clear_profile()
        self._apply_rim()
        QTimer.singleShot(RECONNECT_RETRY_MS, self._retry_monitor)

    def _retry_monitor(self):
        if self._closing or self._input is not None:
            return
        self.start_monitor()
        if self._input is None:
            QTimer.singleShot(RECONNECT_RETRY_MS, self._retry_monitor)

    # -- rim ----------------------------------------------------------------
    @Slot(bytes)
    def feed_report(self, report):
        try:
            state = self.tracker.feed(report)
        except ValueError:
            return
        if not self.tracker.buttons:
            self._last_input = bytes(report)     # newest report with nothing pressed: the idle snapshot
        rim_detection.set_live_state(state, self._live_node())
        if state != self.state:
            self.state = state
            self._apply_rim()
        else:
            self._show_inputs(self.tracker.buttons)

    def _resolve(self):
        """(registry rims to draw, reason lighting is unavailable or None)."""
        state = self.state
        if state is None:
            if self._unavailable:
                return (), f"Couldn't read the wheel input to identify the rim. {LIGHTING_RIM}"
            return (), f"Waiting for wheel input to identify the mounted rim. {LIGHTING_RIM}"
        if not state.mounted:
            return (), f"No rim mounted. {LIGHTING_RIM}"
        if state.ambiguous:
            candidates = registry.identify_rim_selector(state.code).candidates
            return candidates, f"Confirm whether the rim is {state.name} first. {LIGHTING_RIM}"
        rim = _RIMS_BY_NAME.get(state.family)
        if rim is None:
            return (), f"The mounted rim is not recognized. {LIGHTING_RIM}"
        entry = rim_lighting.for_key(rim.key)
        if entry is None or not entry.lighting_editable:
            return (rim,), f"The mounted rim is {rim.name}. {CAPTURE_NEEDED}"
        return (rim,), None

    def _apply_rim(self):
        state = self.state
        rims, reason = self._resolve()
        self.rims = rims
        if state is None:
            self.rim_label.setText(f"Wheel input unavailable: {self._unavailable}" if self._unavailable
                                   else "Mounted rim: waiting for wheel input")
        elif not state.mounted:
            self.rim_label.setText("No rim mounted")
        else:
            self.rim_label.setText(f"Mounted rim: {state.name}")
        self.hint.setText(CONFIRM_PROMPT if state is not None and state.ambiguous else "")
        self.hint.setVisible(bool(self.hint.text()))
        self.forget_button.setEnabled(bool(state and state.mounted and state.confirmed
                                           and state.code in rim_detection.CONFIRMATION_PRESSES))

        rpm = any(rim.layout.rpm_lights for rim in rims)
        display = any(rim.layout.display for rim in rims)
        self.capabilities.setText("  ".join(f"{rim.name}: {_capabilities(rim.layout)}" for rim in rims))
        self.capabilities.setVisible(bool(rims))
        self.display_label.setVisible(display)

        artworks = [(rim_artwork.for_rim(rim), rim.name if len(rims) > 1 else None) for rim in rims]
        if state is not None and state.mounted and not rims:
            self.view.setCurrentWidget(self.input_grid)
        elif artworks and all(art for art, _ in artworks):
            self.diagram.set_artworks(artworks, rpm=rpm, display=display)
            self.view.setCurrentWidget(self.diagram)
        else:
            self.placeholder.setText(self.rim_label.text() + ".")
            self.view.setCurrentWidget(self.placeholder)

        entry = rim_lighting.for_key(rims[0].key) if len(rims) == 1 else None
        self.entry = entry
        editable = entry is not None and entry.lighting_editable and reason is None
        if editable:
            self.lighting.set_rim(entry)
        rev_editor = editable and bool(entry.rev_columns) and "rev_colors" in entry.editable
        self.rev_lights_label.setVisible(rpm and not rev_editor)
        # Tier B/C: the rim note already says a capture is needed; parts such as the FX logo get their own line.
        capture_part = ""
        if editable and entry.capture_parts:
            purpose = entry.capture_purpose
            capture_part = f"{purpose[:1].upper()}{purpose[1:]}: shown only. Editing it needs a capture from this rim."
        self.capture_note.setText(capture_part)
        self.capture_note.setVisible(bool(capture_part))
        needs_capture = entry is not None and state is not None and state.mounted and not state.ambiguous \
            and (not entry.lighting_editable or bool(capture_part))
        self.capture_note_button.setVisible(needs_capture)
        self.lighting.set_sections(buttons=editable, rpm=rev_editor)
        self.lighting.set_rim_block(reason)
        self.lighting.refresh_diagram()
        self._show_inputs(self.tracker.buttons if state is not None else ())
        self._update_capture(state)

    # -- rim capture --------------------------------------------------------
    def _capture_rim(self):
        """The rim description handed to collect_capture(), or None while there is no single rim."""
        state = self.state
        if state is None or not state.mounted or state.ambiguous:
            return None
        family = _RIMS_BY_NAME.get(state.family)
        key = family.key if family else None
        detail = "selector, confirmed by button press" if state.code in rim_detection.CONFIRMATION_PRESSES \
            else "selector" if family else "unrecognized selector"
        return {"key": rim_capture.model_key(key, state.code), "model": state.name, "code": state.code,
                "detection_rule": detail}

    def _update_capture(self, state):
        rim = self._capture_rim()
        self.capture_button.setEnabled(rim is not None)
        if rim is not None and self.capture_offers and rim["key"] not in self._offered \
                and rim_capture.should_offer(rim["key"]) and self._consent().should_ask(rim["key"]):
            self._offered.add(rim["key"])
            QTimer.singleShot(0, lambda: self.share_capture(automatic=True))

    def _consent(self):
        if self.capture_consent is None:
            self.capture_consent = rim_capture.ConsentStore()
        return self.capture_consent

    def share_capture(self, _checked=False, automatic=False):
        rim = self._capture_rim()
        if rim is None:
            return
        try:
            raw = dict(rim_capture.collect_capture(rim))
            raw.setdefault("rim_model", rim["model"])
            raw.setdefault("rim_code", rim["code"])
            raw.setdefault("detection_rule", rim["detection_rule"])
            if self._last_input:
                raw.setdefault("idle_input_hex", self._last_input.hex())
            # The base serial is never collected; refusing it by value guards against it leaking in.
            payload = rim_capture.build_payload(raw, extra_private=(self.tracker.serial,))
        except rim_capture.CaptureError as error:
            if not automatic:       # the automatic offer stays quiet when the profile can't be read
                QMessageBox.information(self, "Share rim capture", str(error))
            return
        dialog = CaptureDialog(payload, self, purpose=rim_capture.capture_purpose(rim["key"]))
        dialog.exec()
        if dialog.outcome == "never":
            self._consent().set(rim["key"], rim_capture.NEVER)
        elif dialog.outcome == "sent":
            self._consent().set(rim["key"], rim_capture.SENT)
        self.capture_outcome = dialog.outcome

    def _show_inputs(self, inputs):
        inputs = frozenset(inputs)
        names = []
        if self.view.currentWidget() is self.diagram:
            self.diagram.show_pressed(inputs)
            several = len(self.diagram.artworks) > 1
            for artwork, control, actions in self.diagram.pressed_controls():
                codes = ", ".join(str(code) for action, code in control.codes if action in actions)
                rim = f"{artwork.name} " if several else ""
                names.append(f"{rim}{control.label} {'/'.join(actions)} (input {codes})")
            unmapped = sorted(inputs - self.diagram.mapped_inputs())
        else:
            self.input_grid.show_pressed(inputs)
            unmapped = sorted(inputs)
        names += [f"input {code}" for code in unmapped]
        self.pressed.setText("Pressed: " + ("; ".join(names) or "none"))

    def forget_confirmation(self):
        self.tracker.forget()
        rim_detection.set_live_state(self.tracker.state, self._live_node())
        self.state = self.tracker.state
        self._apply_rim()

    def closeEvent(self, event):
        self._closing = True
        self.stop_monitor()
        super().closeEvent(event)
