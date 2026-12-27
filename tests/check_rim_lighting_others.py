"""Lighting tables and the shared read/write path for rims other than the GTS, with synthetic profiles.

Nothing here touches a wheel: the simulated HID device comes from check_gts_lighting.
Profiles are synthetic (built from the documented byte map), never captures or presets.
"""

from dataclasses import replace
import unittest
from unittest.mock import patch

import check_gts_lighting as base
import device_registry as registry
import gts_lighting as lighting
from gts_rpm_matrix import RpmPalette, decode_matrix, render_matrix
import rim_capture
import rim_detection
import rim_lighting as rl
import settings_gate


SYNTHETIC_FIRMWARE = 0x42
THRESHOLDS = (20, 30, 40, 50, 60, 70, 80, 85, 90)


def synthetic_profile(rim: rl.RimLighting, *, firmware=SYNTHETIC_FIRMWARE) -> bytes:
    """A clean profile for ``rim``: identity bindings, its LEDs lit, its rev columns rendered, the rest off."""
    report = bytearray(rl.PROFILE_SIZE)
    report[0] = rl.PROFILE_ID
    for slot in rl.BINDING_SLOTS:
        report[slot] = 0 if slot in rim.unused_bindings else slot - 1
    for offset, value in rim.sentinels:
        report[offset] = value
    report[41:50] = bytes(THRESHOLDS)
    report[50] = 95
    for offset in rl.LED_SLOTS:
        report[offset] = 0x90                  # palette 9 (off), static
    for index, (_, offset) in enumerate(rim.buttons):
        report[offset] = (1 + index % 8) << 4  # palette 1-8, static
    for offset in rl.MATRIX_SLOTS:
        report[offset] = 0x95
    if rim.rev_columns:
        columns = rim.rev_columns
        widths = tuple(max(2, 10 - i * 10 // columns) for i in range(columns))
        palette = RpmPalette(widths, (4,) * columns, (1,) * columns, True, 95)
        report[rim.matrix_slots.start:rim.matrix_slots.stop] = render_matrix(palette, THRESHOLDS)
    report[rl.BRIGHTNESS] = 60
    report[rl.MODE] = 0x01
    report[rl.CLUTCH_VALUE] = rl.CLUTCH_DEFAULT
    report[rl.UNDECODED_234] = rl.UNDECODED_234_DEFAULT
    report[rl.OPAQUE_235] = firmware
    return bytes(report)


def verified(rim: rl.RimLighting) -> rl.RimLighting:
    """The entry unchanged (byte 235 is opaque, so no per-rim verification step remains)."""
    return rim


TIER_A = (rl.GTC, rl.FX_PRO, rl.FX)
OTHERS = tuple(rim for rim in rl.RIMS.values() if rim.key != "gts")


class TableTest(unittest.TestCase):
    def test_every_registry_rim_has_an_entry_with_the_planned_tier(self):
        self.assertEqual(set(rl.RIMS), {rim.key for rim in registry.RIMS})
        self.assertEqual({key: rim.tier for key, rim in rl.RIMS.items()},
                         {"gts": "A", "gtc": "A", "fx_pro": "A", "fx": "A", "gt_neo": "B", "neo_x": "B",
                          "gt1": "C", "gt4": "C"})
        self.assertEqual([rim.key for rim in rl.RIMS.values() if rim.lighting_editable], ["gts", "gtc", "fx_pro", "fx"])
        self.assertEqual([rim.key for rim in rl.RIMS.values() if rim.tested], ["gts"])

    def test_led_counts_columns_and_slots(self):
        expected = {"gts": (7, 9), "gtc": (10, 9), "fx_pro": (23, 15), "fx": (15, 0), "gt_neo": (14, 15),
                    "neo_x": (10, 9), "gt1": (0, 0), "gt4": (0, 0)}
        for key, (leds, columns) in expected.items():
            rim = rl.RIMS[key]
            with self.subTest(rim=key):
                self.assertEqual((len(rim.buttons), rim.rev_columns), (leds, columns))
                offsets = [offset for _, offset in rim.buttons]
                self.assertEqual(len(set(offsets)), len(offsets))
                self.assertTrue(all(offset in rl.LED_SLOTS for offset in offsets))
                self.assertEqual(len({name for name, _ in rim.buttons}), len(offsets))
                self.assertTrue(rim.unused_bindings <= set(rl.BINDING_SLOTS))
        # Spot checks from wheel-controls.csv led_bytes.
        self.assertEqual(rl.GTC.button_offsets["Indicator 2"], 60)
        self.assertEqual(rl.FX_PRO.button_offsets["Rotary 1"], 66)
        self.assertEqual([rl.FX_PRO.button_offsets[f"Side light {n}"] for n in range(1, 7)], list(range(68, 74)))
        self.assertEqual(rl.FX.button_offsets["Rotary 1"], 65)
        self.assertEqual(rl.GT_NEO.button_offsets["Rotary 4"], 62)
        self.assertEqual(rl.NEO_X.button_offsets["Rotary 2"], 60)

    def test_byte_235_never_gates_any_rim(self):
        for rim in OTHERS:
            with self.subTest(rim=rim.key):
                self.assertEqual(rim.sentinels, ())       # identity comes from the rim code instead
                for value in (SYNTHETIC_FIRMWARE, 0x00, 0x31, 0xFF):
                    fields = [p.field for p in rl.check_profile(synthetic_profile(rim, firmware=value), rim)]
                    self.assertEqual(fields, [] if rim.tier == "A" else [f"{rim.family} lighting"])
        for value in (0x00, 0x31, 0x42):
            self.assertEqual(rl.check_profile(synthetic_profile(rl.GTS, firmware=value), rl.GTS), [])

    def test_byte_235_may_change_on_readback(self):
        report = synthetic_profile(rl.GTC)
        changed = report[:rl.OPAQUE_235] + b"\x31" + report[rl.OPAQUE_235 + 1:]
        self.assertEqual(rl.readback_mismatches(rl.GTC, report, report, changed), [])

    def test_structural_check_passes_once_firmware_is_verified(self):
        for rim in TIER_A:
            with self.subTest(rim=rim.key):
                self.assertEqual(rl.check_profile(synthetic_profile(rim), verified(rim)), [])

    def test_structural_check_names_bad_led_and_rev_cells(self):
        for rim in TIER_A:
            with self.subTest(rim=rim.key):
                entry = verified(rim)
                name, offset = rim.buttons[-1]
                report = bytearray(synthetic_profile(rim))
                report[offset] = 0xA0                       # palette 10
                problems = rl.check_profile(bytes(report), entry)
                self.assertEqual([(p.field, p.offset) for p in problems], [(f"{name} lighting", offset)])
                if rim.rev_columns:
                    last = rl.MATRIX_START + 10 * (rim.rev_columns - 1)
                    report = bytearray(synthetic_profile(rim))
                    report[last] = 0x07
                    self.assertEqual([p.offset for p in rl.check_profile(bytes(report), entry)], [last])
                # A slot the rim does not use is opaque, even with an invalid value.
                spare = max(rl.LED_SLOTS)
                report = bytearray(synthetic_profile(rim))
                report[spare] = 0xFF
                if rim.rev_columns < rl.MATRIX_COLUMNS:
                    report[rl.MATRIX_START + 10 * rim.rev_columns] = 0xFF
                self.assertEqual(rl.check_profile(bytes(report), entry), [])

    def test_capture_fields_are_snake_case_and_hold_no_raw_matrix(self):
        fields = rl.capture_fields(synthetic_profile(rl.FX_PRO), rl.FX_PRO)
        self.assertIn("side_light_1", fields["leds"])
        self.assertEqual(fields["leds"]["rotary_1"]["offset"], 66)
        self.assertEqual(fields["rev_columns"], 15)
        self.assertNotIn("rpm_matrix", fields)
        self.assertEqual(fields["problems"], [])
        neo = rl.capture_fields(synthetic_profile(rl.GT_NEO), rl.GT_NEO)
        self.assertEqual([p["field"] for p in neo["problems"]], ["gt_neo_lighting"])


class OtherRimIoTest(base.LightingTest):
    """The shared read-modify-write path, driven for each tier A rim through the simulated device."""

    def use_rim(self, rim, *, ack=True):
        entry = verified(rim)
        self.enterContext(patch.dict(rl.RIMS, {rim.key: entry}))
        rim_detection.set_live_state(rim_detection.describe(rim.rim_code))
        self.profile[:] = synthetic_profile(rim)
        self.cleanup = lambda report: report
        if ack:
            settings_gate.acknowledge_lighting(rim.key, base.SERIAL)
        return entry

    def test_reads_use_the_mounted_rims_table(self):
        for rim in TIER_A:
            with self.subTest(rim=rim.key):
                entry = self.use_rim(rim)
                snapshot = lighting.read_lighting()
                self.assertIs(snapshot.rim, entry)
                self.assertEqual(snapshot.button_names, tuple(name for name, _ in rim.buttons))
                if rim.rev_columns:
                    self.assertEqual(len(snapshot.rpm_colors), rim.rev_columns)
                    self.assertTrue(snapshot.rpm_palette_editable)
                else:
                    self.assertIsNone(snapshot.rpm_colors)

    def use_real_rim(self, rim):
        """The shipped entry (no verified firmware): editable behind the untested acknowledgement."""
        rim_detection.set_live_state(rim_detection.describe(rim.rim_code))
        self.profile[:] = synthetic_profile(rim)
        self.cleanup = lambda report: report

    def test_tier_a_reads_editable(self):
        for rim in TIER_A:
            with self.subTest(rim=rim.key):
                self.use_real_rim(rim)
                snapshot = lighting.read_lighting()
                self.assertIs(snapshot.rim, rim)
                self.assertTrue(snapshot.needs_untested_ack)
        self.assertEqual(self.writes, [])

    def test_write_without_the_acknowledgement_is_refused(self):
        for rim in TIER_A:
            with self.subTest(rim=rim.key):
                self.use_real_rim(rim)
                snapshot = self.confirmed()
                name, _ = rim.buttons[0]
                with self.assertRaisesRegex(settings_gate.UntestedLightingError, "not physically tested"):
                    lighting.apply_lighting(snapshot, buttons={name: lighting.ButtonLighting("White", "Static")})
                with self.assertRaises(settings_gate.UntestedLightingError):
                    lighting.apply_lighting(snapshot, brightness=5)
                self.assertEqual(self.writes, [])
                self.assertEqual(bytes(self.profile), synthetic_profile(rim))

    def test_real_entry_write_preserves_byte_235(self):
        self.use_real_rim(rl.FX_PRO)
        settings_gate.acknowledge_lighting("fx_pro", base.SERIAL)
        before = bytes(self.profile)
        snapshot = self.confirmed()
        lighting.apply_lighting(snapshot, brightness=25)
        self.assertEqual([i for i in range(241) if self.written_images()[0][i] != before[i]], [rl.BRIGHTNESS])
        # A wheel that changes byte 235 on its own is tolerated; HIDRelay never writes it.
        self.writes.clear()
        self.tamper = lambda report: report[:235] + b"\x31" + report[236:] if report[231] == 35 else report
        snapshot = lighting.read_lighting()
        lighting.apply_lighting(snapshot, brightness=35)
        self.assertTrue(all(image[235] == SYNTHETIC_FIRMWARE for image in self.written_images()))

    def test_tier_b_and_c_rims_are_never_read_for_editing(self):
        for key in ("gt_neo", "neo_x"):
            rim_detection.set_live_state(rim_detection.describe(rl.RIMS[key].rim_code))
            with self.subTest(rim=key), self.assertRaisesRegex(rim_detection.RimMismatch, "needs a capture"):
                lighting.read_lighting()
        rim_detection.set_live_state(rim_detection.describe(1, "GT4"))
        with self.assertRaisesRegex(rim_detection.RimMismatch, "needs a capture"):
            lighting.read_lighting()
        self.assertEqual(self.writes, [])

    def test_read_modify_write_touches_only_that_rims_led_bytes(self):
        for rim in TIER_A:
            with self.subTest(rim=rim.key):
                self.writes.clear()
                self.use_rim(rim)
                before = bytes(self.profile)
                snapshot = self.confirmed()
                name, offset = rim.buttons[-1]
                setting = lighting.ButtonLighting("White", snapshot.buttons[-1].effect)
                after = lighting.apply_lighting(snapshot, buttons={name: setting})
                image = self.written_images()[0]
                self.assertEqual([i for i in range(241) if image[i] != before[i]], [offset])
                self.assertEqual(image[offset], 0x80 | before[offset] & 0x0F)
                self.assertEqual(after.buttons[-1].color, "White")

    def test_rev_colour_edit_stays_inside_the_rims_columns(self):
        for rim in (rl.GTC, rl.FX_PRO):
            with self.subTest(rim=rim.key):
                self.writes.clear()
                self.use_rim(rim)
                before = bytes(self.profile)
                snapshot = self.confirmed()
                colours = (8,) * rim.rev_columns
                lighting.apply_lighting(snapshot, rpm_colors=colours)
                changed = [i for i in range(241) if self.written_images()[0][i] != before[i]]
                self.assertTrue(changed)
                self.assertTrue(all(i in rim.matrix_slots for i in changed), changed)
                self.assertEqual(decode_matrix(bytes(self.profile[rim.matrix_slots.start:rim.matrix_slots.stop])).normal,
                                 colours)

    def test_fx_logo_matrix_and_thresholds_stay_read_only(self):
        self.use_rim(rl.FX)
        snapshot = self.confirmed()
        with self.assertRaisesRegex(ValueError, "does not allow changing: thresholds"):
            lighting.apply_lighting(snapshot, rpm_thresholds=(10,) + THRESHOLDS[1:])
        with self.assertRaisesRegex(ValueError, "does not allow changing: redline"):
            lighting.apply_lighting(snapshot, rpm_redline_threshold=99)
        self.assertEqual(self.writes, [])

    def test_side_lights_change_colour_only(self):
        self.use_rim(rl.FX_PRO)
        snapshot = self.confirmed()
        with self.assertRaisesRegex(ValueError, "kept as read"):
            lighting.apply_lighting(snapshot, buttons={"Side light 1": lighting.ButtonLighting("Red", "Flag")})
        self.assertEqual(self.writes, [])

    def test_readback_tolerates_the_rims_cleanup_and_rejects_others(self):
        self.use_rim(rl.GTC)
        snapshot = self.confirmed()
        # The wheel zeroes an unused binding slot and normalizes an unused LED slot: accepted.
        self.cleanup = lambda report: report[:19] + b"\x00" + report[20:74] + bytes((rl._led_rule(0xF7),)) + report[75:]
        self.profile[74] = 0xF7
        self.profile[19] = 0x33
        snapshot = lighting.read_lighting()
        lighting.apply_lighting(snapshot, brightness=40)
        self.assertEqual(len(self.writes), 12)
        self.assertEqual(self.profile[19], 0)

    def test_failed_readback_restores_the_rims_backup(self):
        entry = self.use_rim(rl.FX_PRO)
        before = bytes(self.profile)
        snapshot = self.confirmed()
        offset = entry.button_offsets["Rotary 5"]
        self.tamper = lambda report: report[:offset] + b"\x70" + report[offset + 1:] if report[231] == 30 else report
        with self.assertRaisesRegex(OSError, "did not confirm.*restored and verified.*FX Pro lighting backup"):
            lighting.apply_lighting(snapshot, brightness=30)
        self.assertEqual(self.written_images()[-1], before)
        self.assertEqual(bytes(self.profile), before)

    def test_untested_rims_need_the_per_serial_and_rim_acknowledgement(self):
        self.use_rim(rl.GTC, ack=False)
        snapshot = self.confirmed()
        self.assertTrue(snapshot.needs_untested_ack)
        with self.assertRaises(settings_gate.UntestedLightingError):
            lighting.apply_lighting(snapshot, brightness=10)
        self.assertEqual(self.writes, [])
        # The acknowledgement is bound to the rim: an FX acknowledgement does not unlock the GTC.
        settings_gate.acknowledge_lighting("fx", base.SERIAL)
        self.assertTrue(snapshot.needs_untested_ack)
        self.assertIn("serial ending 0001", lighting.untested_warning(snapshot))
        lighting.acknowledge_untested(snapshot)
        self.assertFalse(snapshot.needs_untested_ack)
        lighting.apply_lighting(snapshot, brightness=10)
        self.assertEqual(self.profile[231], 10)
        # Bound to the serial too, and the policy switch still turns untested writes off.
        self.assertFalse(settings_gate.lighting_acknowledged("gtc", "OTHER-SERIAL"))
        with patch.dict("os.environ", {"HIDRELAY_UNTESTED_SETTINGS": "disabled"}):
            self.assertIn("disabled", settings_gate.lighting_write_block("gtc", base.SERIAL, tested=False))
        self.assertIsNone(settings_gate.lighting_write_block("gts", None, tested=True))

    def test_capture_collector_output_is_accepted_by_rim_capture(self):
        for rim, state in ((rl.GT_NEO, rim_detection.describe(6)), (rl.FX, rim_detection.describe(2)),
                           (None, rim_detection.describe(9))):
            with self.subTest(rim=rim.key if rim else "unrecognized"):
                rim_detection.set_live_state(state)
                self.profile[:] = synthetic_profile(rim or rl.GT1)
                info = {"key": rim.key if rim else "unrecognized-9", "model": state.name, "code": state.code,
                        "detection_rule": "selector"}
                raw = lighting.collect_capture(info)
                self.assertEqual(set(raw), {"base_model", "usb_revision", "firmware_number", "profile_hex", "decoded",
                                            "rim_model", "rim_code", "detection_rule"})
                raw["idle_input_hex"] = "01" + "00" * 38
                payload = rim_capture.build_payload(raw, version="1.0", os_label="Linux")
                rim_capture.verify_payload(payload)
                self.assertEqual(payload["report_90"], bytes(self.profile).hex())
                self.assertNotIn(base.SERIAL, rim_capture.payload_json(payload))
                if rim is not None:
                    self.assertEqual(payload["decoded"]["rim_table"], rim.key)
        self.assertEqual(self.writes, [])

    def test_collector_refuses_when_the_rim_changed(self):
        rim_detection.set_live_state(rim_detection.describe(6))
        with self.assertRaises(rim_capture.CaptureUnavailable):
            lighting.collect_capture({"key": "fx", "model": "FX", "code": 2, "detection_rule": "selector"})


def load_tests(loader, tests, pattern):
    """Run this module's tests only (not the GTS tests inherited through the simulated device)."""
    suite = unittest.TestSuite()
    for case in (TableTest, OtherRimIoTest):
        for name in loader.getTestCaseNames(case):
            if name in case.__dict__:
                suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
