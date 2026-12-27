"""Check the Lighting tab offscreen with simulated input reports and a simulated lighting profile."""

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

import device_registry as registry
import gts_lighting
import gts_lighting_widget
import rim_lighting
import settings_gate
import rim_artwork
import rim_detection as rd
import rim_diagram_widget
from rim_diagram_widget import LIGHTING_RIM, RimWidget
from rim_drawing import SWATCH_COLORS


def report(rim=0, *codes, size=39):
    data = bytearray(size)
    data[0] = 1
    data[28] = rim
    for code in codes:
        byte, bit = divmod(100 + code - 1, 8)
        data[byte] |= 1 << bit
    return bytes(data)


GTS, FX, GT_NEO, FX_PRO, SHARED = (registry.RIMS_BY_KEY[key].selector
                                   for key in ("gts", "fx", "gt_neo", "fx_pro", "gt1"))
SNAPSHOT = gts_lighting.LightingSnapshot(
    "Blue", "Static", 80, (10, 20, 30, 40, 50, 60, 70, 80, 90), 95, True, None, (1, 2, 3), bytes(241),
    rpm_colors=(4, 4, 4, 3, 3, 3, 1, 1, 1), rpm_redline_colors=(5,) * 9, rpm_redline_enabled=True,
    buttons=tuple(gts_lighting.ButtonLighting(color, "Static") for color in
                  ("Yellow", "Red", "Cyan", "Blue", "Green", "Orange", "Blue")),
)


class LightingTabTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(rd.set_live_state, None)
        rd.set_live_state(None)
        # Simulated devices only: no hidraw node is ever opened and lighting I/O is mocked.
        self.enterContext(patch.object(rim_diagram_widget, "open_wheel_input",
                                       side_effect=ValueError("simulated: no wheel")))
        self.read = self.enterContext(patch.object(gts_lighting, "read_lighting", return_value=SNAPSHOT))
        self.apply = self.enterContext(patch.object(gts_lighting, "apply_lighting"))
        self.widget = RimWidget(Path(directory.name) / "rim.json")
        self.widget.set_serial("S1")
        self.widget.resize(900, 900)
        self.widget.show()
        self.addCleanup(self.widget.close)
        self.lighting = self.widget.lighting

    def wait_for(self, condition):
        deadline = monotonic() + 5
        while not condition() and monotonic() < deadline:
            self.app.processEvents()
            sleep(0.01)
        self.assertTrue(condition())

    def read_gts(self):
        self.lighting.set_tab_active(True)
        self.widget.feed_report(report(GTS))
        self.wait_for(lambda: self.lighting._snapshot is not None)

    def visible(self, widget):
        return widget.isVisibleTo(self.widget)

    def test_nothing_read_or_written_before_a_gts_is_seen(self):
        self.lighting.set_tab_active(True)
        self.widget.start_monitor()
        self.assertIn("Wheel input unavailable", self.widget.rim_label.text())
        self.assertIn(LIGHTING_RIM, self.lighting.rim_note.text())
        self.assertFalse(self.lighting.refresh_button.isEnabled())
        self.assertFalse(self.lighting.apply_button.isEnabled())
        self.read.assert_not_called()
        self.widget.feed_report(report(GTS))
        self.wait_for(lambda: not self.lighting.busy and self.read.called)
        self.read.assert_called_once_with()
        self.assertFalse(self.visible(self.lighting.rim_note))

    def test_disconnect_clears_rim_and_lighting_state(self):
        self.read_gts()
        self.assertIsNotNone(rd.live_state())
        self.widget._input = SimpleNamespace(close=lambda: None, deleteLater=lambda: None)
        self.widget.input_lost()
        self.assertIsNone(rd.live_state())
        self.assertIsNone(self.widget.state)
        self.assertIsNone(self.widget._input)
        self.assertIsNone(self.lighting._snapshot)
        self.assertIn("disconnected", self.widget.rim_label.text())
        self.assertFalse(self.lighting.apply_button.isEnabled())
        # A write must detect the rim afresh; with no input to read it is refused.
        with patch.object(rd, "probe_rim", return_value=None) as probe:
            with self.assertRaises(rd.RimMismatch):
                rd.require_rim("GTS")
        probe.assert_called_once_with()

    def test_stopping_the_monitor_forgets_the_rim(self):
        self.read_gts()
        self.widget._input = SimpleNamespace(close=lambda: None, deleteLater=lambda: None, node=(1, 2, 3))
        self.widget.feed_report(report(GTS))
        self.assertIsNone(rd.live_state((1, 2, 4)))
        self.assertIsNotNone(rd.live_state((1, 2, 3)))
        self.widget.stop_monitor()
        self.assertIsNone(rd.live_state())

    def test_gts_shows_presses_and_lighting_on_one_drawing(self):
        self.read_gts()
        self.widget.feed_report(report(GTS, 3, 4, 22))
        self.assertEqual(self.widget.diagram.pressed_buttons(), {"B3", "B4"})
        text = self.widget.pressed.text()
        for part in ("Bottom press (input 3)", "Upper right press (input 4)", "Left 7-way switch up (input 22)"):
            self.assertIn(part, text)
        self.assertEqual(self.widget.diagram.button_color("B1"), "Yellow")
        self.assertEqual(self.widget.diagram.button_color("B4"), "Blue")
        self.lighting.rpm_preview.setValue(45)
        leds = self.widget.diagram.rpm_leds()
        self.assertEqual(len(leds), 9)
        self.assertEqual([lit for _, lit in leds], [True] * 4 + [False] * 5)
        self.assertEqual(leds[0][0], SWATCH_COLORS[gts_lighting.COLOR_CHOICES[3]])
        self.lighting.rpm_preview.setValue(100)       # at or above the redline: redline colours
        redline = SWATCH_COLORS[gts_lighting.COLOR_CHOICES[4]]
        self.assertEqual(self.widget.diagram.rpm_leds(), [(redline, True)] * 9)
        self.apply.assert_not_called()

    def test_draft_colours_preview_on_the_drawing_without_writing(self):
        self.read_gts()
        self.lighting.color.setCurrentText("Red")
        self.assertEqual(self.widget.diagram.button_color("B4"), "Red")
        self.apply.assert_not_called()

    def test_selecting_on_the_drawing_selects_in_the_controls(self):
        self.read_gts()
        QTest.mouseClick(self.widget.diagram.markers["B1"], Qt.MouseButton.LeftButton)
        self.assertEqual(self.lighting.button.currentData(), "B1")
        self.assertTrue(self.widget.diagram.markers["B1"].isChecked())
        self.assertEqual(self.lighting.current_color.text(), "Yellow")
        QTest.mouseClick(self.widget.diagram.led_markers[6], Qt.MouseButton.LeftButton)
        self.assertEqual(self.lighting.selected_led(), 6)
        self.assertIs(self.app.focusWidget(), self.lighting.rpm_color_fields["rpm_colors"][6])

    def test_gts_lower_knob_presses_are_inputs_19_and_21(self):
        # Verified on a real GTS (2026-12-27): the blank control left of button 3 sends
        # input 19 and the one right of it sends input 21.
        import rim_artwork
        art = rim_artwork.load("gts")
        by_code = {code: control for control in art.controls for _, code in control.codes}
        three = by_code[3]
        self.assertLess(by_code[19].x, three.x)
        self.assertGreater(by_code[21].x, three.x)

    def test_rear_paddles_are_mirrored_into_the_front_view(self):
        # Verified on a real GTS (2026-12-27): input 13 is the right shift paddle seen from the
        # driver's seat. SimPro lists rear controls as seen from behind, so they must be mirrored.
        import rim_artwork
        for key in ("gts", "fx", "fx_pro", "gtc", "gt_neo", "neo_x"):
            art = rim_artwork.load(key)
            sides = {code: control.x > art.centre for control in art.controls if control.rear
                     for _, code in control.codes}
            self.assertTrue(sides[13], key)
            self.assertFalse(sides[14], key)

    def test_brightness_is_a_whole_rim_setting_apart_from_button_lighting(self):
        self.read_gts()
        self.assertTrue(self.visible(self.lighting.rim_group))
        self.assertTrue(self.lighting.rim_group.isAncestorOf(self.lighting.brightness))
        self.assertFalse(self.lighting.button_group.isAncestorOf(self.lighting.brightness))
        self.assertTrue(self.lighting.button_group.isAncestorOf(self.lighting.color))

    def test_presses_never_change_the_lighting_selection(self):
        self.read_gts()
        self.widget.feed_report(report(GTS, 1))
        self.assertEqual(self.lighting.button.currentData(), "B4")

    def test_live_rim_swap(self):
        self.read_gts()
        self.assertEqual(self.widget.rim_label.text(), "Mounted rim: GTS")
        self.assertTrue(self.visible(self.lighting.button_group))
        self.assertTrue(self.visible(self.lighting.stage_group))
        self.assertFalse(self.visible(self.widget.rev_lights_label))
        self.assertTrue(self.lighting.apply_button.isVisibleTo(self.widget))
        self.assertEqual([a.key for a, _ in self.widget.diagram.artworks], ["gts"])

        self.widget.feed_report(report(FX, 7, 26))
        self.assertEqual(self.widget.rim_label.text(), "Mounted rim: FX")
        self.assertIn("12 buttons, 3 rotaries, 4 thumb wheels", self.widget.capabilities.text())
        self.assertEqual([a.key for a, _ in self.widget.diagram.artworks], ["fx"])
        # FX: tier A buttons and encoders (colour grid); the logo stays display-only.
        self.assertTrue(self.visible(self.lighting.button_group))
        self.assertTrue(self.visible(self.lighting.led_grid))
        self.assertFalse(self.visible(self.lighting.stage_group))   # FX has no RPM lights
        self.assertFalse(self.visible(self.widget.display_label))
        self.assertTrue(self.visible(self.lighting.actions_row))
        self.assertFalse(self.visible(self.lighting.rim_note))
        self.assertIn("FX logo lighting", self.widget.capture_note.text())
        self.wait_for(lambda: not self.lighting.busy)
        self.assertIsNone(self.lighting._snapshot)               # GTS profile dropped, never shown as FX
        self.assertIn("Center 7-way switch press (input 26)", self.widget.pressed.text())
        self.assertIn("Left button 1 press (input 7)", self.widget.pressed.text())

        self.widget.feed_report(report(0))
        self.assertEqual(self.widget.rim_label.text(), "No rim mounted")
        self.assertIs(self.widget.view.currentWidget(), self.widget.placeholder)
        self.assertFalse(self.visible(self.widget.capabilities))
        self.assertFalse(self.lighting.refresh_button.isEnabled())

        reads = self.read.call_count
        self.widget.feed_report(report(GTS))
        self.wait_for(lambda: self.read.call_count == reads + 1 and not self.lighting.busy)
        self.assertEqual(self.widget.rim_label.text(), "Mounted rim: GTS")
        self.assertTrue(self.visible(self.lighting.button_group))
        self.assertTrue(self.lighting.refresh_button.isEnabled())
        self.assertEqual(len(self.widget.diagram.led_markers), 9)
        self.assertEqual(self.widget.diagram.button_color("B1"), "Yellow")

    def test_other_rim_with_rpm_lights_only_draws_the_strip(self):
        self.lighting.set_tab_active(True)
        for selector, name in ((GT_NEO, "GT Neo"),):
            with self.subTest(rim=name):
                self.widget.feed_report(report(selector, 1))
                self.assertFalse(self.visible(self.lighting.stage_group))   # the editor is GTS-only
                self.assertFalse(self.visible(self.lighting.redline_group))
                self.assertFalse(self.visible(self.lighting.button_group))
                self.assertTrue(self.visible(self.widget.rev_lights_label))
                self.assertEqual(self.widget.rev_lights_label.text(),
                                 rim_diagram_widget.REV_LIGHTS_SHOWN)
                self.assertTrue(self.widget.diagram.artworks[0][0].rpm)     # strip still drawn
                self.assertEqual(self.widget.diagram.led_markers, [])       # but not selectable
                self.assertFalse(self.lighting.refresh_button.isEnabled())
                self.assertIn(name, self.lighting.rim_note.text())
                self.assertIn(rim_diagram_widget.CAPTURE_NEEDED, self.lighting.rim_note.text())
                self.assertTrue(self.visible(self.widget.capture_note_button))
        self.read.assert_not_called()
        self.widget.feed_report(report(FX))
        self.assertFalse(self.visible(self.widget.rev_lights_label))

    def test_display_label_only_for_rims_with_a_display(self):
        self.widget.feed_report(report(FX_PRO))
        self.assertTrue(self.visible(self.widget.display_label))
        self.widget.feed_report(report(FX))
        self.assertFalse(self.visible(self.widget.display_label))

    def test_shared_rim_shows_both_drawings_until_confirmed(self):
        self.widget.feed_report(report(SHARED))
        self.assertIn("GT1/GT4", self.widget.rim_label.text())
        self.assertIn("press N (button 2) for GT1", self.widget.hint.text())
        self.assertEqual([a.key for a, _ in self.widget.diagram.artworks], ["gt1", "gt4"])
        self.assertIn("Confirm whether the rim is GT1/GT4", self.lighting.rim_note.text())
        self.widget.feed_report(report(SHARED, 7))
        self.assertEqual(self.widget.rim_label.text(), "Mounted rim: GT4")
        self.assertEqual([a.key for a, _ in self.widget.diagram.artworks], ["gt4"])
        self.assertFalse(self.visible(self.widget.hint))
        self.assertTrue(self.widget.forget_button.isEnabled())
        self.widget.forget_confirmation()
        self.assertIn("GT1/GT4", self.widget.rim_label.text())
        self.assertIs(rd.live_state().ambiguous, True)
        with self.assertRaises(rd.RimMismatch):
            rd.require_rim("GTS")

    def test_write_guard_still_refuses_for_other_rims(self):
        self.widget.feed_report(report(FX))
        with self.assertRaises(rd.RimMismatch):
            rd.require_rim("GTS")
        self.widget.feed_report(report(GTS))
        rd.require_rim("GTS")

    def test_unrecognized_rim_uses_the_input_grid(self):
        self.widget.feed_report(report(9, 4, 12))
        self.assertIs(self.widget.view.currentWidget(), self.widget.input_grid)
        self.assertEqual(self.widget.input_grid.pressed_inputs(), {4, 12})
        self.assertIn("not recognized", self.lighting.rim_note.text())

    def test_drawing_is_read_only_for_non_lighting_controls(self):
        self.widget.feed_report(report(FX))
        marker = next(iter(self.widget.diagram.controls.values()))
        QTest.mouseClick(marker, Qt.MouseButton.LeftButton)
        self.assertFalse(marker.isCheckable())
        self.assertEqual(self.widget.diagram.markers, {})

    def test_tab_fits_the_default_window_width_with_a_read_profile(self):
        self.widget.resize(880, 680)        # the 900 px window minus the tab frame
        self.read_gts()
        self.app.processEvents()
        scroll = self.widget.findChild(QScrollArea)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        for swatch, slider, field in zip(self.lighting.rpm_color_fields["rpm_colors"],
                                         self.lighting.rpm_sliders, self.lighting.rpm_thresholds):
            self.assertLess(swatch.y(), slider.y())
            self.assertLess(slider.y(), field.y())

    def test_malformed_report_ignored(self):
        self.widget.feed_report(b"\x02abc")
        self.assertIn("waiting for wheel input", self.widget.rim_label.text())


def rim_snapshot(rim, **extra):
    """A simulated, already confirmed lighting read for ``rim`` (a rim_lighting entry)."""
    columns = rim.rev_columns if "rev_colors" in rim.editable else 0
    buttons = tuple(gts_lighting.ButtonLighting(gts_lighting.COLOR_CHOICES[i % 8], "Static")
                    for i in range(len(rim.buttons)))
    primary = [name for name, _ in rim.buttons].index(gts_lighting.primary_button(rim))
    fields = dict(rpm_colors=(4,) * columns, rpm_redline_colors=(1,) * columns, rpm_redline_enabled=True,
                  rpm_palette_editable=True) if columns else {}
    fields.update(extra)
    profile = SimpleNamespace(usb_serial="SIMULATED-0001")
    return gts_lighting.LightingSnapshot(
        buttons[primary].color, "Static", 60, (20, 30, 40, 50, 60, 70, 80, 85, 90), 95, True, profile, (1, 2, 3),
        bytes(241), buttons=buttons, rim=rim, **fields)


class OtherRimTabTest(LightingTabTest):
    """Tier A editors sized from the rim's entry; tier B/C editors hidden behind a capture request."""

    def setUp(self):
        super().setUp()
        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": config.name}))
        self.read.side_effect = self.simulated_read

    @staticmethod
    def simulated_read():
        state = rd.live_state()
        rim = rim_lighting.for_family(state.family) if state is not None else None
        if rim is None or not rim.lighting_editable:
            raise rd.RimMismatch("simulated: no editable rim mounted")
        return rim_snapshot(rim)

    def mount(self, key):
        self.lighting.set_tab_active(True)
        self.widget.feed_report(report(registry.RIMS_BY_KEY[key].selector))
        if rim_lighting.RIMS[key].lighting_editable:
            self.wait_for(lambda: self.lighting._snapshot is not None and not self.lighting.busy)

    def test_tier_a_editors_are_sized_from_the_entry(self):
        for key, leds, columns in (("gtc", 10, 9), ("fx_pro", 23, 15), ("fx", 15, 0)):
            with self.subTest(rim=key):
                self.mount(key)
                rim = rim_lighting.RIMS[key]
                self.assertIs(self.lighting.rim, rim)
                self.assertTrue(self.visible(self.lighting.led_grid))
                self.assertFalse(self.visible(self.lighting.button))       # the GTS picker is GTS-only
                self.assertEqual(list(self.lighting._grid_rows), [name for name, _ in rim.buttons])
                self.assertEqual(len(self.lighting._grid_rows), leds)
                self.assertEqual(self.visible(self.lighting.stage_group), bool(columns))
                if columns:
                    swatches = self.lighting.rpm_color_fields["rpm_colors"]
                    self.assertEqual(len(swatches), columns)
                    self.assertTrue(all(self.visible(swatch) for swatch in swatches))
                    self.assertEqual(sum(self.visible(label) for label in self.lighting.rpm_labels), columns)
                    self.assertEqual(self.visible(self.lighting.stage_caption), columns != 9)
                    self.assertEqual(len(self.lighting.rpm_thresholds), 9)
                self.assertFalse(self.visible(self.lighting.rim_note))
                self.assertTrue(self.lighting.refresh_button.isEnabled())

    def test_side_light_effects_are_not_editable(self):
        self.mount("fx_pro")
        color, effect = self.lighting._grid_rows["Side light 1"]
        self.assertTrue(color.isEnabled())
        self.assertFalse(effect.isEnabled())
        self.assertTrue(self.lighting._grid_rows["Rotary 1"][1].isEnabled())

    def test_tier_b_and_c_hide_the_editors_and_offer_a_capture(self):
        for key in ("gt_neo", "neo_x"):
            with self.subTest(rim=key):
                self.mount(key)
                self.assertFalse(self.visible(self.lighting.button_group))
                self.assertFalse(self.visible(self.lighting.stage_group))
                self.assertFalse(self.visible(self.lighting.actions_row))
                self.assertIn("Lighting control needs a capture from this rim", self.lighting.rim_note.text())
                self.assertTrue(self.visible(self.widget.capture_note_button))
        self.widget.feed_report(report(SHARED))
        self.widget.feed_report(report(SHARED, 7))            # confirmed GT4, tier C
        self.assertFalse(self.visible(self.lighting.button_group))
        self.assertIn("needs a capture", self.lighting.rim_note.text())
        self.assertTrue(self.visible(self.widget.capture_note_button))
        self.read.assert_not_called()

    def test_untested_rim_warns_once_before_the_first_write(self):
        self.mount("gtc")
        color, _effect = self.lighting._grid_rows["Indicator 1"]
        # Editable before any capture: the editors are enabled, and the warning comes at the first write.
        self.assertTrue(all(c.isEnabled() and e.isEnabled() for c, e in self.lighting._grid_rows.values()))
        self.assertTrue(all(s.isEnabled() for s in self.lighting.rpm_thresholds))
        self.assertFalse(self.visible(self.widget.capture_note_button))
        self.assertFalse(self.lighting.capture_button.isVisibleTo(self.widget))
        color.setCurrentIndex(color.findText("White"))
        self.assertTrue(self.lighting.apply_button.isEnabled())
        with patch.object(gts_lighting_widget.QMessageBox, "warning",
                          return_value=gts_lighting_widget.QMessageBox.StandardButton.No) as warning, \
                patch.object(gts_lighting_widget.QMessageBox, "question") as question:
            self.lighting.apply_button.click()
        self.assertIn("not been physically tested with the GTC", warning.call_args.args[2])
        question.assert_not_called()
        self.apply.assert_not_called()
        with patch.object(gts_lighting_widget.QMessageBox, "warning",
                          return_value=gts_lighting_widget.QMessageBox.StandardButton.Yes) as warning, \
                patch.object(gts_lighting_widget.QMessageBox, "question",
                             return_value=gts_lighting_widget.QMessageBox.StandardButton.Apply) as question:
            self.lighting.apply_button.click()
            self.wait_for(lambda: self.apply.called)
        self.assertIn("Indicator 1 color from", question.call_args.args[2])
        self.assertEqual(self.apply.call_args.kwargs, {"buttons": {"Indicator 1": gts_lighting.ButtonLighting("White", "Static")}})
        self.assertTrue(settings_gate.lighting_acknowledged("gtc", "SIMULATED-0001"))
        self.assertFalse(settings_gate.lighting_acknowledged("fx", "SIMULATED-0001"))

    def test_gts_never_shows_the_untested_warning(self):
        self.read.side_effect = None
        self.read_gts()
        self.assertFalse(self.visible(self.lighting.led_grid))
        self.assertTrue(self.visible(self.lighting.button))
        self.assertFalse(SNAPSHOT.needs_untested_ack)

    def test_save_lighting_screenshots(self):
        folder = os.environ.get("LIGHTING_SCREENSHOTS")
        if not folder:
            self.skipTest("set LIGHTING_SCREENSHOTS to a folder to save offscreen screenshots")
        Path(folder).mkdir(parents=True, exist_ok=True)
        self.widget.resize(1000, 1400)
        for key in ("gtc", "fx_pro", "fx", "gt_neo"):
            self.mount(key)
            self.app.processEvents()
            scroll = self.widget.findChild(QScrollArea)
            body = scroll.widget()
            image = body.grab()
            self.assertTrue(image.save(str(Path(folder) / f"lighting-{key}-body.png")))
            self.assertTrue(self.widget.grab().save(str(Path(folder) / f"lighting-{key}.png")))


def load_tests(loader, tests, pattern):
    """Do not rerun the inherited GTS tab tests through OtherRimTabTest."""
    suite = unittest.TestSuite()
    for case in (LightingTabTest, OtherRimTabTest, ArtworkTest):
        for name in loader.getTestCaseNames(case):
            if case is not OtherRimTabTest or name in case.__dict__:
                suite.addTest(case(name))
    return suite


class ArtworkTest(unittest.TestCase):
    def test_every_registry_rim_has_a_drawing_mapping_every_input(self):
        for rim in registry.RIMS:
            with self.subTest(rim=rim.name):
                art = rim_artwork.for_rim(rim)
                self.assertIsNotNone(art)
                codes = art.input_codes()
                self.assertEqual(len(codes), len(set(codes)), "an input is drawn twice")
                self.assertEqual(len(codes), rim.digital_inputs)
                kinds = [c.kind for c in art.controls]
                self.assertEqual(kinds.count("button"), rim.layout.buttons)
                self.assertEqual(kinds.count("rotary"), rim.layout.rotaries)
                self.assertEqual(kinds.count("thumb_wheel"), rim.layout.thumb_wheels)
                self.assertEqual(kinds.count("seven_way"), rim.layout.seven_way)
                self.assertEqual(kinds.count("knob"), rim.layout.push_knobs)
                self.assertEqual(kinds.count("clutch"), rim.layout.clutch_paddles)
                self.assertGreaterEqual(kinds.count("paddle"), rim.layout.shift_paddles)
                if rim.layout.rpm_lights:
                    self.assertIsNotNone(art.rpm)
                if rim.layout.display:
                    self.assertIsNotNone(art.display)
                self.assertEqual(len({c.label for c in art.controls}), len(art.controls), "labels must differ")

    def test_every_drawing_has_a_shape_outline(self):
        for rim in registry.RIMS:
            with self.subTest(rim=rim.name):
                art = rim_artwork.for_rim(rim)
                self.assertTrue(art.shapes)
                x0, y0, x1, y1 = art.bounds()
                self.assertLess(x0, x1)
                self.assertLess(y0, y1)

    def test_path_parser_accepts_relative_commands_and_rejects_others(self):
        ops = rim_artwork.parse_path("M10,10 l5 0 5 5 H0 v-3 C1 2 3 4 5 6 q1 1 2 2 Z m1 1 h2 z")
        self.assertEqual(ops[:5], (("M", 10, 10), ("L", 15, 10), ("L", 20, 15), ("L", 0, 15), ("L", 0, 12)))
        self.assertEqual(ops[6], ("Q", 6, 7, 7, 8))
        self.assertEqual(ops[8:], (("M", 11, 11), ("L", 13, 11), ("Z",)))
        for bad in ("A 1 1 0 0 1 5 5", "M 1", "10 10", "M 1 1 L 2 x", "M 1 1 Z 2 2"):
            with self.assertRaises(ValueError):
                rim_artwork.parse_path(bad)

    def test_gts_lighting_buttons_keep_the_verified_mapping(self):
        lights = rim_artwork.load("gts").lights()
        self.assertEqual(sorted(lights), [f"B{n}" for n in range(1, 8)])
        for name, control in lights.items():
            self.assertEqual(control.codes, (("press", int(name[1:])),))
        self.assertEqual(rim_artwork.load("gts").rpm[4], gts_lighting.RPM_STAGE_COUNT)

    def test_drawings_render_offscreen(self):
        QApplication.instance() or QApplication([])
        from rim_drawing import RimDrawing
        for rim in registry.RIMS:
            with self.subTest(rim=rim.name):
                drawing = RimDrawing()
                drawing.resize(400, 300)
                art = rim_artwork.for_rim(rim)
                drawing.set_artworks([art], rpm=rim.layout.rpm_lights, display=rim.layout.display)
                drawing.show_pressed(set(art.input_codes()))
                self.assertEqual(len(drawing.pressed_controls()),
                                 sum(1 for c in art.controls if any(a != "button mode" for a, _ in c.codes)))
                self.assertFalse(drawing.grab().isNull())
                drawing.close()


if __name__ == "__main__":
    unittest.main()
