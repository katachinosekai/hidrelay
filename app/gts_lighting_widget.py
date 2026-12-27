"""Native lighting controls (button colours and RPM lights) for every rim with an editable table.

The GTS keeps its tested flow (button picker plus colour/effect fields). Other
tier A rims get a colour grid with one row per LED and an RPM editor sized
from their ``rim_lighting`` entry.
"""

from functools import partial
import json
import os

from PySide6.QtCore import QObject, QRunnable, QSignalBlocker, QSize, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QMessageBox,
    QMenu, QPushButton, QScrollArea, QSlider, QSpinBox, QToolButton, QVBoxLayout, QWidget,
)

import gts_lighting
import rim_lighting
from gts_wheel_map import SWATCH_COLORS, GtsWheelMap
from setting_help import InfoButton, add_help_row


_SWATCH_COLORS = SWATCH_COLORS
MAX_REV_COLUMNS = rim_lighting.MATRIX_COLUMNS


def _swatch_icon(name):
    image = QPixmap(22, 14)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setPen(QColor("#777777"))
        painter.setBrush(QColor(_SWATCH_COLORS[name]))
        painter.drawRoundedRect(0, 0, 21, 13, 3, 3)
        if name == "Off":
            painter.setPen(QColor("#eeeeee"))
            painter.drawLine(7, 10, 14, 3)
    return QIcon(image)


def _percentage_slider(field, orientation, name):
    slider = QSlider(orientation, minimum=field.minimum(), maximum=field.maximum(), pageStep=5)
    slider.setAccessibleName(name)
    slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    slider.valueChanged.connect(field.setValue)
    field.valueChanged.connect(slider.setValue)
    return slider


class _ColorSwatch(QToolButton):
    color_changed = Signal(int)

    def __init__(self, name):
        super().__init__(popupMode=QToolButton.ToolButtonPopupMode.InstantPopup)
        self._label = name
        self.setIconSize(QSize(22, 14))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        menu = QMenu(self)
        self._actions = []
        for index, color in enumerate(gts_lighting.COLOR_CHOICES, start=1):
            action = menu.addAction(_swatch_icon(color), color)
            action.setCheckable(True)
            action.triggered.connect(partial(self._choose, index))
            self._actions.append(action)
        self.setMenu(menu)
        self.set_color(0)

    def set_color(self, value):
        value = value or 0
        for index, action in enumerate(self._actions, start=1):
            action.setChecked(index == value)
        color = self._actions[value - 1] if value else None
        self.setIcon(color.icon() if color else QIcon())
        description = f"{self._label}, {color.text()}" if color else self._label
        self.setAccessibleName(description)
        self.setToolTip(description)

    def _choose(self, value):
        self.set_color(value)
        self.color_changed.emit(value)


class _LightingResult(QObject):
    finished = Signal(object, object)


class _LightingJob(QRunnable):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.result = _LightingResult()

    def run(self):
        try:
            snapshot = self.action()
        except (OSError, ValueError, RuntimeError) as error:
            self.result.finished.emit(None, error)
        else:
            self.result.finished.emit(snapshot, None)


class GtsLightingWidget(QWidget):
    busy_changed = Signal(bool)
    # Emitted with rim_lighting.capture_profile() output when a profile check fails
    # and the user asks for a capture; the rim-capture export can connect here.
    capture_requested = Signal(object)

    def __init__(self, embedded=False):
        """With ``embedded`` the caller lays out the groups and the wheel map itself."""
        super().__init__()
        self.embedded = embedded
        self._snapshot = None
        self._job = None
        self._applying = False
        self._available = True
        self._read_on_entry = False
        self._palette_draft = {}
        self._button_saved = {}
        self._button_draft = {}
        self._rim_block = None
        self._capture = None
        self._tab_active = False
        self._sections = (True, True)
        self._rim = rim_lighting.GTS
        self._grid_rows = {}

        layout = QVBoxLayout() if embedded else QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        settings = QVBoxLayout(body)
        scroll.setWidget(body)
        if not embedded:
            layout.addWidget(scroll, 1)
        self._parts = (layout, scroll)   # keep the parts alive until an embedding parent takes them
        self.rim_note = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.rim_note.setAccessibleName("Why lighting control is unavailable")
        self.rim_note.hide()
        settings.addWidget(self.rim_note)
        button_group = QGroupBox("Button lighting")
        self.button_group = button_group
        wheel_layout = QHBoxLayout(button_group)
        self.wheel_map = GtsWheelMap()
        self.wheel_map.button_selected.connect(self._select_button)
        self.wheel_map.led_selected.connect(self.select_led)
        if not embedded:
            wheel_layout.addWidget(self.wheel_map)
        fields = QWidget()
        form = QFormLayout(fields)
        self._form = form
        wheel_layout.addWidget(fields, 1)
        self.brightness = QSpinBox(suffix="%", minimum=0, maximum=100,
                                   buttonSymbols=QSpinBox.ButtonSymbols.NoButtons)
        self.brightness.valueChanged.connect(self._update_controls)
        self.brightness.setAccessibleName("Brightness percentage")
        self.brightness_slider = _percentage_slider(self.brightness, Qt.Orientation.Horizontal, "Brightness slider")
        brightness_row = QWidget()
        brightness_layout = QHBoxLayout(brightness_row)
        brightness_layout.setContentsMargins(0, 0, 0, 0)
        brightness_layout.addWidget(self.brightness_slider, 1)
        brightness_layout.addWidget(self.brightness)
        brightness_row.setFocusProxy(self.brightness)
        # Brightness applies to every light on the rim, so it lives in its own group
        # above the per-button controls instead of beside them (user feedback 2026-12-26).
        rim_group = QGroupBox("Whole rim")
        self.rim_group = rim_group
        rim_form = QFormLayout(rim_group)
        add_help_row(rim_form, "&Brightness (all lights)", brightness_row,
                     "Sets one brightness for every button, encoder and rev light on the rim. "
                     "It doesn't change individual button colours.")
        self.button = QComboBox()
        self.button.addItem(self._label("B4"), "B4")
        self.button.currentIndexChanged.connect(self._load_button)
        form.addRow("&Button", self.button)
        self.effect = QComboBox()
        self.effect.addItems(gts_lighting.EFFECT_CHOICES)
        self.effect.currentIndexChanged.connect(self._stage_button)
        self.current_color = QLabel("—", textFormat=Qt.TextFormat.PlainText)
        self.color = QComboBox()
        self.color.addItems(gts_lighting.COLOR_CHOICES)
        self.color.currentIndexChanged.connect(self._stage_button)
        self.effect_help = add_help_row(form, "&Effect assignment", self.effect, "")
        self.saved_color_help = add_help_row(form, "Saved color", self.current_color, "")
        self.color_help = add_help_row(form, "New &color", self.color, "")
        # Other rims: one row per LED (colour and effect), built by set_rim().
        self.led_grid = QWidget()
        self.led_grid.setAccessibleName("LED colours")
        self._led_grid_layout = QGridLayout(self.led_grid)
        self._led_grid_layout.setContentsMargins(0, 0, 0, 0)
        form.addRow(self.led_grid)
        form.setRowVisible(self.led_grid, False)
        settings.addWidget(rim_group)
        settings.addWidget(button_group)

        stage_group = QGroupBox("RPM lights")
        self.stage_group = stage_group
        stages = QGridLayout(stage_group)
        self.rpm_labels = []
        self.rpm_thresholds = []
        self.rpm_sliders = []
        self._all_color_fields = {"rpm_colors": [], "rpm_redline_colors": []}
        self._stages_layout = stages
        for index in range(MAX_REV_COLUMNS):
            name = f"LED {index + 1}"
            label = QLabel(name)
            self.rpm_labels.append(label)
            color = _ColorSwatch(f"{name} normal color")
            color.color_changed.connect(partial(self._stage_led_color, "rpm_colors", index))
            stages.setColumnStretch(index, 1 if index < gts_lighting.RPM_STAGE_COUNT else 0)
            stages.addWidget(label, 0, index, Qt.AlignmentFlag.AlignHCenter)
            stages.addWidget(color, 1, index, Qt.AlignmentFlag.AlignHCenter)
            self._all_color_fields["rpm_colors"].append(color)
            if index >= gts_lighting.RPM_STAGE_COUNT:
                label.hide()
                color.hide()
                continue
            # The nine stage thresholds sit under LEDs 1-9 (one stage per LED on 9-LED rims).
            stage = QSpinBox(suffix="%", minimum=0, maximum=100,
                             buttonSymbols=QSpinBox.ButtonSymbols.NoButtons)
            stage.setAccessibleName(f"{name} threshold percentage")
            label.setBuddy(stage)
            slider = _percentage_slider(stage, Qt.Orientation.Vertical, f"{name} threshold slider")
            slider.setFixedHeight(96)
            stages.addWidget(slider, 2, index, Qt.AlignmentFlag.AlignHCenter)
            stages.addWidget(stage, 3, index, Qt.AlignmentFlag.AlignHCenter)
            stage.valueChanged.connect(self._update_controls)
            self.rpm_sliders.append(slider)
            self.rpm_thresholds.append(stage)
        self.stage_caption = QLabel("The sliders set the nine RPM stage thresholds (stage 1 at the left); "
                                    "the colours above are per LED.", wordWrap=True)
        self.stage_caption.hide()
        stages.addWidget(self.stage_caption, 6, 0, 1, MAX_REV_COLUMNS)
        saved_redline_row = QWidget()
        saved_redline_layout = QHBoxLayout(saved_redline_row)
        saved_redline_layout.setContentsMargins(0, 0, 0, 0)
        self.saved_redline = QLabel("Saved redline —", textFormat=Qt.TextFormat.PlainText)
        saved_redline_layout.addWidget(self.saved_redline)
        saved_redline_layout.addWidget(InfoButton("Saved redline", "RPM threshold edits preserve the saved redline."))
        saved_redline_layout.addStretch()
        self.saved_redline_row = saved_redline_row
        stages.addWidget(saved_redline_row, 4, 0, 1, gts_lighting.RPM_STAGE_COUNT)
        preview_row = QHBoxLayout()
        preview_label = QLabel("RPM &preview")
        self.rpm_preview = QSlider(Qt.Orientation.Horizontal, minimum=0, maximum=100, value=100, pageStep=5)
        self.rpm_preview.setAccessibleName("RPM preview percentage")
        preview_label.setBuddy(self.rpm_preview)
        self.rpm_preview_value = QLabel("100%")
        self.rpm_preview.valueChanged.connect(self._update_rpm_preview)
        preview_row.addWidget(preview_label)
        preview_row.addWidget(self.rpm_preview, 1)
        preview_row.addWidget(self.rpm_preview_value)
        preview_row.addWidget(InfoButton("RPM preview", "Shows on the diagram which RPM lights would be lit at this "
                                         "share of the redline. Nothing is sent to the wheel."))
        stages.addLayout(preview_row, 5, 0, 1, gts_lighting.RPM_STAGE_COUNT)
        settings.addWidget(stage_group)

        self.redline_group = QGroupBox("Redline")
        redline = QGridLayout(self.redline_group)
        self._redline_layout = redline
        self.redline_labels = []
        for index in range(MAX_REV_COLUMNS):
            name = f"LED {index + 1}"
            label = QLabel(name)
            color = _ColorSwatch(f"{name} redline color")
            label.setBuddy(color)
            color.color_changed.connect(partial(self._stage_led_color, "rpm_redline_colors", index))
            redline.setColumnStretch(index, 1 if index < gts_lighting.RPM_STAGE_COUNT else 0)
            redline.addWidget(label, 0, index, Qt.AlignmentFlag.AlignHCenter)
            redline.addWidget(color, 1, index, Qt.AlignmentFlag.AlignHCenter)
            label.setVisible(index < gts_lighting.RPM_STAGE_COUNT)
            self.redline_labels.append(label)
            self._all_color_fields["rpm_redline_colors"].append(color)

        redline_options = QHBoxLayout()
        self.redline_enabled = QCheckBox("&Redline effect")
        self.redline_enabled.toggled.connect(self._update_controls)
        redline_options.addWidget(self.redline_enabled)
        redline_options.addWidget(InfoButton("Redline effect", "Uses the redline colors at the redline threshold."))
        redline_options.addStretch()
        threshold_label = QLabel("&Threshold")
        self.redline_threshold = QSpinBox(suffix="%", minimum=0, maximum=100,
                                          buttonSymbols=QSpinBox.ButtonSymbols.NoButtons)
        self.redline_threshold.setAccessibleName("Redline threshold percentage")
        self.redline_threshold.valueChanged.connect(self._update_controls)
        threshold_label.setBuddy(self.redline_threshold)
        redline_options.addWidget(threshold_label)
        redline_options.addWidget(self.redline_threshold)
        redline_options.addWidget(InfoButton("Redline threshold",
                                             "Sets the threshold at or above the highest ordinary RPM stage."))
        redline.addLayout(redline_options, 2, 0, 1, gts_lighting.RPM_STAGE_COUNT)
        self.redline_group.hide()
        settings.addWidget(self.redline_group)
        self.rpm_constraint = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        settings.addWidget(self.rpm_constraint)
        settings.addStretch()
        self._load_led_colors()

        self.capture_button = QPushButton("Save profile &capture…")
        self.capture_button.setToolTip("Saves the raw lighting profile and what HIDRelay decoded from it, "
                                       "without serial numbers, to help add support for this profile.")
        self.capture_button.clicked.connect(self._save_capture)
        self.capture_button.hide()
        self.refresh_button = QPushButton("&Read lighting")
        self.refresh_button.clicked.connect(self.refresh)
        self.apply_button = QPushButton("&Apply lighting")
        self.apply_button.clicked.connect(self._apply)
        self.actions_row = QWidget()
        actions = QHBoxLayout(self.actions_row)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addWidget(self.capture_button)
        actions.addStretch()
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.apply_button)
        layout.addWidget(self.actions_row)

        self.unavailable_note = QLabel(
            "Lighting controls are paused while the bridge or another wheel operation is running.", wordWrap=True,
        )
        layout.addWidget(self.unavailable_note)
        self.status = QLabel("Waiting to read the wheel lighting profile.",
                             textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        self.status.setAccessibleName("Lighting status")
        layout.addWidget(self.status)
        self._load_button()
        self._update_controls()

    @property
    def busy(self):
        return self._job is not None

    def set_available(self, available):
        self._available = available
        self._update_controls()
        self._read_when_available()

    def set_tab_active(self, active):
        self._tab_active = active
        self._read_on_entry = active and not self.busy
        self._read_when_available()

    def clear_profile(self):
        """Drop the profile read from a wheel that is gone; it is read again once a rim is detected."""
        if self._snapshot is not None:
            self._show_snapshot(None)
            self.status.setText("Read the lighting again after the wheel reconnects.")
            self._read_on_entry = self._tab_active
            self._update_controls()

    @property
    def rim_block(self):
        return self._rim_block

    def set_rim_block(self, reason):
        """Disable reading and writing while ``reason`` (the mounted rim isn't a confirmed GTS) is set.

        The rim guard in gts_lighting still refuses every write on its own; this keeps
        the controls honest. A profile read for an earlier rim is dropped.
        """
        if reason == self._rim_block:
            return
        self._rim_block = reason
        self.rim_note.setText(reason or "")
        self.rim_note.setVisible(bool(reason))
        if reason and not self.busy and self._snapshot is not None:
            self._show_snapshot(None)
            self.status.setText("Read the lighting again once the GTS rim is mounted.")
            self._read_on_entry = self._tab_active
        self._update_controls()
        self._read_when_available()

    @property
    def rpm_color_fields(self):
        """The colour swatches of the mounted rim's RPM LEDs (nine on the GTS)."""
        columns = self._rim.rev_columns or gts_lighting.RPM_STAGE_COUNT
        return {name: fields[:columns] for name, fields in self._all_color_fields.items()}

    @property
    def rim(self):
        return self._rim

    @property
    def grid_mode(self):
        """Every rim except the GTS edits its LEDs in a colour grid."""
        return self._rim.key != rim_lighting.GTS.key

    @property
    def primary(self):
        return gts_lighting.primary_button(self._rim)

    def _label(self, button):
        return gts_lighting.button_label(self._rim, button)

    def set_rim(self, rim):
        """Size the editors for ``rim`` (a rim_lighting entry). A profile read for another rim is dropped."""
        rim = rim or rim_lighting.GTS
        if rim is self._rim:
            return
        self._rim = rim
        columns = rim.rev_columns or gts_lighting.RPM_STAGE_COUNT
        for index in range(MAX_REV_COLUMNS):
            shown = index < columns
            self._stages_layout.setColumnStretch(index, 1 if shown else 0)
            self._redline_layout.setColumnStretch(index, 1 if shown else 0)
            self.rpm_labels[index].setVisible(shown)
            self.redline_labels[index].setVisible(shown)
        stage_names = columns != gts_lighting.RPM_STAGE_COUNT
        for index, (stage, slider) in enumerate(zip(self.rpm_thresholds, self.rpm_sliders)):
            name = f"Stage {index + 1}" if stage_names else f"LED {index + 1}"
            stage.setAccessibleName(f"{name} threshold percentage")
            slider.setAccessibleName(f"{name} threshold slider")
        self.stage_caption.setVisible(stage_names)
        self._build_led_grid()
        rows = (self.button, *(field.parentWidget() for field in (self.effect, self.current_color, self.color)))
        for row in rows:
            self._form.setRowVisible(row, not self.grid_mode)
        self._form.setRowVisible(self.led_grid, self.grid_mode)
        if not self.busy:
            self._show_snapshot(None)
        self._read_on_entry = self._tab_active   # a read still running for the old rim is dropped, then redone
        self._update_controls()
        self._read_when_available()

    def _build_led_grid(self):
        while self._led_grid_layout.count():
            item = self._led_grid_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()               # deleteLater is deferred; never paint the old rim's rows
                widget.setParent(None)
                widget.deleteLater()
        self._grid_rows = {}
        if not self.grid_mode:
            return
        for column, title in enumerate(("LED", "Color", "Effect")):
            header = QLabel(f"<b>{title}</b>")
            self._led_grid_layout.addWidget(header, 0, column)
        for row, (name, _offset) in enumerate(self._rim.buttons, start=1):
            label = QLabel(name, textFormat=Qt.TextFormat.PlainText)
            color = QComboBox()
            for choice in gts_lighting.COLOR_CHOICES:
                color.addItem(_swatch_icon(choice), choice)
            color.setAccessibleName(f"{name} color")
            effect = QComboBox()
            effect.addItems(gts_lighting.EFFECT_CHOICES)
            effect.setAccessibleName(f"{name} effect")
            if name in self._rim.colour_only:
                effect.setToolTip("This light's effect is kept as read; only its colour can change.")
            label.setBuddy(color)
            color.currentIndexChanged.connect(partial(self._stage_grid_row, name))
            effect.currentIndexChanged.connect(partial(self._stage_grid_row, name))
            self._led_grid_layout.addWidget(label, row, 0)
            self._led_grid_layout.addWidget(color, row, 1)
            self._led_grid_layout.addWidget(effect, row, 2)
            self._grid_rows[name] = (color, effect)

    def _stage_grid_row(self, name, _index=None):
        color, effect = self._grid_rows[name]
        if name in self._button_draft and color.currentText() and effect.currentText():
            self._button_draft[name] = gts_lighting.ButtonLighting(color.currentText(), effect.currentText())
            self._update_controls()

    def _load_grid(self):
        for name, (color, effect) in self._grid_rows.items():
            draft = self._button_draft.get(name)
            with QSignalBlocker(color), QSignalBlocker(effect):
                color.setCurrentIndex(color.findText(draft.color) if draft else -1)
                effect.setCurrentIndex(effect.findText(draft.effect) if draft else -1)

    def set_sections(self, *, buttons, rpm):
        """Show only the lighting sections the mounted rim has."""
        self._sections = (buttons, rpm)
        self.button_group.setVisible(buttons)
        self.rim_group.setVisible(buttons or rpm)
        self.stage_group.setVisible(rpm)
        self.redline_group.setVisible(rpm and bool(self._palette_draft))
        self.actions_row.setVisible(buttons or rpm)
        self.status.setVisible(buttons or rpm)
        self._update_controls()

    @Slot(int)
    def select_led(self, index):
        """Select an RPM light from the diagram: focus its controls and mark it."""
        for number, label in enumerate(self.rpm_labels):
            font = label.font()
            font.setBold(number == index)
            label.setFont(font)
        self.wheel_map.show_led_selection(index)
        swatch = self.rpm_color_fields["rpm_colors"][index]
        target = swatch if swatch.isVisible() and swatch.isEnabled() else self.rpm_thresholds[index]
        target.setFocus(Qt.FocusReason.OtherFocusReason)

    def selected_led(self):
        return next((i for i, label in enumerate(self.rpm_labels) if label.font().bold()), None)

    def _read_when_available(self):
        if self._read_on_entry and self.refresh_button.isEnabled():
            self._read_on_entry = False
            if not self._changes():
                self._start(gts_lighting.read_lighting, applying=False)

    @Slot()
    def _load_button(self):
        button = self.button.currentData()
        saved = self._button_saved.get(button)
        draft = self._button_draft.get(button)
        self.current_color.setText(saved.color if saved else "—")
        with QSignalBlocker(self.color), QSignalBlocker(self.effect):
            self.color.setCurrentIndex(self.color.findText(draft.color) if draft else -1)
            self.effect.setCurrentIndex(self.effect.findText(draft.effect) if draft else -1)
        name = self._label(button)
        self.effect_help.set_help(f"Stores the lighting effect assigned to {name}.")
        self.saved_color_help.set_help(f"Shows the verified color read from {name}.")
        self.color_help.set_help(f"Sets the color for the lighting effect on {name}.")
        self._update_wheel_map()

    @Slot(str)
    def _select_button(self, button):
        self.button.setCurrentIndex(self.button.findData(button))
        self._update_wheel_map()

    def refresh_diagram(self):
        """Push the lighting state to the diagram again, after it switched rims."""
        self._update_wheel_map()

    def _update_wheel_map(self):
        selectable = self._button_saved if self._available and not self.busy and not self._rim_block else ()
        self.wheel_map.show_selection(self.button.currentData(), selectable)
        self.wheel_map.show_button_lighting(self._button_draft)
        self._update_rpm_preview()

    @Slot()
    def _update_rpm_preview(self):
        """Colour the diagram's RPM lights from the drafts at the preview level. Display only."""
        level = self.rpm_preview.value()
        self.rpm_preview_value.setText(f"{level}%")
        leds = []
        if self._snapshot is not None:
            thresholds = [stage.value() for stage in self.rpm_thresholds]
            palette = self._palette_draft
            redline = (bool(palette) and self.redline_enabled.isChecked()
                       and level >= self.redline_threshold.value())
            colors = palette.get("rpm_redline_colors" if redline else "rpm_colors") if palette else None
            columns = self._rim.rev_columns or len(thresholds)
            for index in range(columns):
                # One stage per LED on 9-LED rims; wider strips share the nine stages evenly (preview only).
                threshold = thresholds[min(len(thresholds) - 1, index * len(thresholds) // columns)]
                value = colors[index] if colors and index < len(colors) else 0
                color = SWATCH_COLORS[gts_lighting.COLOR_CHOICES[value - 1]] if value else None
                leds.append((color, level > 0 and level >= threshold))
        self.wheel_map.show_rpm_leds(leds)

    @Slot()
    def _stage_button(self):
        button = self.button.currentData()
        color, effect = self.color.currentText(), self.effect.currentText()
        if button in self._button_draft and color and effect:
            self._button_draft[button] = gts_lighting.ButtonLighting(color, effect)
            self._update_controls()

    def _load_led_colors(self):
        for name, fields in self._all_color_fields.items():
            values = self._palette_draft.get(name)
            saved = getattr(self._snapshot, name, None) if self._snapshot else None
            for index, field in enumerate(fields):
                shown = bool(values) and index < len(values)
                field.set_color(values[index] if shown else 0)
                field.setVisible(shown)
                # A colour the matrix does not show cannot be changed without the full layout.
                field.setProperty("hidden_color", bool(saved) and index < len(saved) and saved[index] is None)

    def _stage_led_color(self, name, index, value):
        if name in self._palette_draft and self._palette_draft[name][index] is not None:
            self._palette_draft[name][index] = value
            self._update_controls()

    def _changes(self):
        snapshot = self._snapshot
        if snapshot is None:
            return {}
        changes = {}
        primary = self.primary
        grid = self.grid_mode
        b4 = self._button_draft[primary]
        if b4.color != snapshot.color and not grid:
            changes["color"] = b4.color
        if snapshot.supports_extended_editing:
            if b4.effect != snapshot.effect and not grid:
                changes["effect"] = b4.effect
            buttons = {
                name: draft for name, draft in self._button_draft.items()
                if (grid or name != primary) and draft != self._button_saved[name]
            }
            if buttons:
                changes["buttons"] = buttons
            brightness = self.brightness.value()
            if brightness != snapshot.brightness:
                changes["brightness"] = brightness
            thresholds = tuple(stage.value() for stage in self.rpm_thresholds)
            if thresholds != snapshot.rpm_thresholds and "thresholds" in self._rim.editable:
                changes["rpm_thresholds"] = thresholds
        for name, draft in self._palette_draft.items():
            selected = tuple(draft)
            if selected != getattr(snapshot, name):
                changes[name] = selected
        if self._palette_draft:
            if (snapshot.rpm_redline_enabled is not None
                    and self.redline_enabled.isChecked() != snapshot.rpm_redline_enabled):
                changes["rpm_redline_enabled"] = self.redline_enabled.isChecked()
            if self.redline_threshold.value() != snapshot.rpm_redline:
                changes["rpm_redline_threshold"] = self.redline_threshold.value()
        return changes

    @Slot()
    def _update_controls(self):
        available = self._available and not self.busy and not self._rim_block
        writable = available and self._snapshot is not None and not self._snapshot.first_run
        extended = writable and self._snapshot.supports_extended_editing
        self.unavailable_note.setVisible(not self._available and not self.busy)
        self.refresh_button.setEnabled(available)
        self.button.setEnabled(extended and len(self._button_saved) > 1)
        self._update_wheel_map()
        self.color.setEnabled(writable)
        self.effect.setEnabled(extended)
        for name, (color, effect) in self._grid_rows.items():
            row_editable = extended and name in self._button_saved and "buttons" in self._rim.editable
            color.setEnabled(row_editable)
            effect.setEnabled(row_editable and name not in self._rim.colour_only)
        self.brightness.setEnabled(extended)
        self.brightness_slider.setEnabled(extended)
        palette_editable = extended and bool(self._palette_draft)
        layout_editable = palette_editable and self._snapshot.rpm_palette_editable
        self.redline_group.setEnabled(palette_editable)
        self.redline_enabled.setEnabled(layout_editable)
        for fields in self.rpm_color_fields.values():
            for field in fields:
                field.setEnabled(palette_editable and (layout_editable or not field.property("hidden_color")))
        stage_editable = extended and "thresholds" in self._rim.editable
        for field in (*self.rpm_thresholds, *self.rpm_sliders):
            field.setEnabled(stage_editable)
        changes = self._changes() if writable else {}
        threshold_error = ""
        if "rpm_thresholds" in changes or "rpm_redline_threshold" in changes:
            try:
                thresholds = changes.get("rpm_thresholds", self._snapshot.rpm_thresholds)
                gts_lighting.validate_rpm_thresholds(self._snapshot, thresholds,
                                                      redline=changes.get("rpm_redline_threshold"))
            except ValueError as error:
                threshold_error = str(error)
        self.rpm_constraint.setText(threshold_error)
        self.rpm_constraint.setVisible(bool(threshold_error) and self._sections[1])
        self.rpm_preview.setEnabled(self._snapshot is not None)
        self.apply_button.setEnabled(writable and bool(changes) and not threshold_error)

    @Slot()
    def refresh(self):
        if not self.refresh_button.isEnabled():
            return
        if self._changes():
            choice = QMessageBox.question(
                self, "Refresh lighting", "Discard your changes and read the wheel lighting profile again?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if choice != QMessageBox.StandardButton.Discard:
                return
        if self.refresh_button.isEnabled():
            self._start(gts_lighting.read_lighting, applying=False)

    @Slot()
    def _apply(self):
        if not self.apply_button.isEnabled():
            return
        snapshot = self._snapshot
        changes = self._changes()
        summary = []
        primary = self._label(self.primary)
        if "effect" in changes:
            summary.append(f"{primary} effect from {snapshot.effect} to {changes['effect']}")
        if "color" in changes:
            summary.append(f"{primary} color from {snapshot.color} to {changes['color']}")
        for button, setting in changes.get("buttons", {}).items():
            previous = self._button_saved[button]
            if previous.color != setting.color:
                summary.append(f"{self._label(button)} color from {previous.color} to {setting.color}")
            if previous.effect != setting.effect:
                summary.append(f"{self._label(button)} effect from {previous.effect} to {setting.effect}")
        if "brightness" in changes:
            summary.append(f"Brightness from {snapshot.brightness}% to {changes['brightness']}%")
        if "rpm_thresholds" in changes:
            for index, (before, after) in enumerate(zip(snapshot.rpm_thresholds, changes["rpm_thresholds"])):
                if before != after:
                    summary.append(f"RPM stage {index + 1} from {before}% to {after}%")
        for name, label in (("rpm_colors", "normal"), ("rpm_redline_colors", "redline")):
            if name in changes:
                for index, (before, after) in enumerate(zip(getattr(snapshot, name), changes[name]), start=1):
                    if before != after:
                        colors = gts_lighting.COLOR_CHOICES
                        summary.append(f"LED {index} {label} color from {colors[before - 1]} to {colors[after - 1]}")
        if "rpm_redline_enabled" in changes:
            summary.append("Enable redline effect" if changes["rpm_redline_enabled"] else "Disable redline effect")
        if "rpm_redline_threshold" in changes:
            summary.append(f"Redline threshold from {snapshot.rpm_redline}% to {changes['rpm_redline_threshold']}%")
        if not self._acknowledge_untested(snapshot):
            return
        choice = QMessageBox.question(
            self, "Apply lighting",
            "Save these lighting changes to the wheel?\n\n" + "\n".join(summary),
            QMessageBox.StandardButton.Apply | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if choice == QMessageBox.StandardButton.Apply and self.apply_button.isEnabled():
            self._start(partial(gts_lighting.apply_lighting, snapshot, **changes), applying=True)

    def _acknowledge_untested(self, snapshot):
        """Untested rims: ask once per wheelbase serial and rim before the first lighting write."""
        if not snapshot.needs_untested_ack:
            return True
        choice = QMessageBox.warning(
            self, f"{snapshot.rim.family} lighting is not physically tested",
            gts_lighting.untested_warning(snapshot),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
            self.status.setText("Lighting was not changed. Writes on this untested rim need the acknowledgement.")
            return False
        try:
            gts_lighting.acknowledge_untested(snapshot)
        except (OSError, ValueError) as error:
            self.status.setText(f"Could not save the acknowledgement. {error}")
            return False
        return True

    def _start(self, action, *, applying):
        self._applying = applying
        self._job = _LightingJob(action)
        self._job.result.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self.status.setText(
            "Applying and verifying the wheel lighting settings…" if applying
            else "Reading the wheel lighting profile…"
        )
        self._update_controls()
        self.busy_changed.emit(True)
        QThreadPool.globalInstance().start(self._job)

    @Slot(object, object)
    def _finished(self, snapshot, error):
        if snapshot is not None and snapshot.rim.key != self._rim.key:
            # Read for a different rim than the editors are sized for (the rim changed meanwhile).
            snapshot = None
            error = error or "The mounted rim changed. Read the lighting again"
        if self._rim_block and snapshot is not None:
            # The rim changed while the job ran; never show or edit a profile for another rim.
            snapshot = None
            error = error or "The mounted rim changed. Read the lighting again once the GTS rim is mounted"
        self._capture = getattr(error, "capture", None)
        self.capture_button.setVisible(self._capture is not None)
        message = (str(error) or type(error).__name__) if error is not None else ""
        applying = self._applying
        self._job = None
        if snapshot is not None and snapshot.first_run:
            snapshot = self._confirm_first_run(snapshot)
        self._show_snapshot(snapshot)
        if error and applying:
            self.status.setText(
                f"Could not verify the applied lighting settings. {message}\n"
                "Read the wheel lighting profile to continue."
            )
        elif self._capture is not None:
            self.status.setText(message + ". Editing is disabled.")
        elif error:
            self.status.setText(f"Could not read the wheel lighting profile. {message}")
        elif snapshot.first_run:
            self.status.setText("Lighting read from the wheel. Editing stays off until you confirm the "
                                "preview: select Refresh to see it again.")
        elif applying:
            self.status.setText("Lighting settings applied and verified on the wheel.")
        elif snapshot.changed_since_last_seen:
            self.status.setText("Lighting settings read from the wheel. Changed since HIDRelay last saw this "
                                "wheel: " + ", ".join(snapshot.changed_since_last_seen) + ".")
        else:
            self.status.setText("Lighting settings read from the wheel.")
        self._update_controls()
        self.busy_changed.emit(False)
        self._read_when_available()

    def _confirm_first_run(self, snapshot):
        """First read of this wheel: show what was read and backed up, and ask before enabling edits."""
        choice = QMessageBox.question(
            self, "Edit lighting on this wheel?",
            "HIDRelay read and checked this wheel's lighting profile and saved a backup.\n\n"
            + gts_lighting.describe_preview(snapshot)
            + "\n\nAllow HIDRelay to edit this wheel's lighting? Every change is backed up, "
            "verified on the wheel, and restored if the wheel does not confirm it.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
            return snapshot
        try:
            return gts_lighting.confirm_wheel(snapshot)
        except OSError as error:
            self.status.setText(f"Could not save the wheel record. {error}")
            return snapshot

    @Slot()
    def _save_capture(self):
        if self._capture is None:
            return
        self.capture_requested.emit(self._capture)
        if self.embedded:
            return      # the Lighting tab opens the share dialog (with Save to file) instead
        path, _ = QFileDialog.getSaveFileName(self, "Save profile capture", "hidrelay-rim-capture.json",
                                              "JSON files (*.json)")
        if not path:
            return
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(self._capture, file, indent=2, sort_keys=True)
                file.write("\n")
        except OSError as error:
            self.status.setText(f"Could not save the profile capture. {error}")
        else:
            self.status.setText(f"Profile capture saved to {path}.")

    def _show_snapshot(self, snapshot):
        self._snapshot = snapshot
        self._button_saved = {}
        primary = self.primary
        if snapshot and snapshot.supports_extended_editing:
            self._button_saved = dict(zip(snapshot.button_names, snapshot.buttons or ()))
        if snapshot:
            self._button_saved[primary] = gts_lighting.ButtonLighting(snapshot.color, snapshot.effect)
        self._button_draft = self._button_saved.copy()
        selected = self.button.currentData()
        with QSignalBlocker(self.button):
            self.button.clear()
            for button in self._button_saved or ((primary,) if primary else ()):
                self.button.addItem(self._label(button), button)
            self.button.setCurrentIndex(self.button.findData(selected if selected in self._button_saved else primary))
        self._load_button()
        self._load_grid()
        self._palette_draft = {}
        if snapshot and snapshot.rpm_colors is not None and snapshot.rpm_redline_colors is not None:
            self._palette_draft = {
                "rpm_colors": list(snapshot.rpm_colors), "rpm_redline_colors": list(snapshot.rpm_redline_colors),
            }
        with QSignalBlocker(self.redline_enabled), QSignalBlocker(self.redline_threshold):
            self.redline_enabled.setChecked(bool(snapshot and snapshot.rpm_redline_enabled))
            self.redline_threshold.setValue(snapshot.rpm_redline if self._palette_draft else 0)
        self._load_led_colors()
        self.redline_group.setVisible(bool(self._palette_draft) and self._sections[1])
        self.brightness.setValue(snapshot.brightness if snapshot and snapshot.brightness is not None else 0)
        for index, stage in enumerate(self.rpm_thresholds):
            stage.setValue(snapshot.rpm_thresholds[index] if snapshot else 0)
        redline = f"{snapshot.rpm_redline}%" if snapshot and snapshot.rpm_redline <= 100 else "—"
        self.saved_redline.setText(f"Saved redline {redline}")
        self.saved_redline_row.setVisible(not self._palette_draft)
        self.refresh_button.setText("&Refresh" if snapshot else "&Read lighting")
        self._update_controls()

