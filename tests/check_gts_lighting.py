"""Exercise GTS lighting reads and verified writes with a simulated HID device.

Fixtures are lighting profiles read from the owner's wheel. A lighting profile holds
no serial number or other personal data:
- gts-profile-simpro-leftovers.bin: Dec 23, after SimPro left buffer bytes in unused slots.
- gts-profile-sanitized-live.bin: Dec 26, the same settings after the wheel's clean-up.
- gts-profile-live-235-zero.bin: later Dec 26 read, bytes 233/234/235 = 0x11/0x50/0x00.
"""

from contextlib import ExitStack
from io import StringIO
from dataclasses import replace
import json
import os
from pathlib import Path
from struct import pack, pack_into
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from alpha_profile import DESCRIPTOR_SHA256, HID_USB_ALPHA, WheelProfile
from bridge_state import reserve_wheel_access
import rim_detection
import rim_lighting as rl
import gts_lighting as lighting
from gts_rpm_matrix import RpmPalette, render_matrix
import wheelbase_settings as wheelbase


FIXTURES = Path(__file__).resolve().parent / "fixtures"
LEFTOVERS = (FIXTURES / "gts-profile-simpro-leftovers.bin").read_bytes()
LIVE = (FIXTURES / "gts-profile-sanitized-live.bin").read_bytes()
LIVE_235_ZERO = (FIXTURES / "gts-profile-live-235-zero.bin").read_bytes()
SERIAL = "SIMULATED-SERIAL-0001"
PROFILE = WheelProfile(
    model="Alpha Ultimate", event_path=Path("/dev/input/event52"), raw_path=Path("/dev/hidraw123"),
    usb_path=Path("/sys/devices/example"), usb_inode=123, descriptor_sha256=DESCRIPTOR_SHA256,
    usb_revision="0210", output_matches=True, usb_serial=SERIAL,
)
RAW_FD = 812
# The live sample's matrix comes from this palette; LEDs 8 and 9 only flash, so the
# matrix alone does not show their normal colour or row length.
LIVE_PALETTE = RpmPalette((10, 9, 8, 7, 6, 5, 4, 3, 3), (4, 4, 4, 3, 3, 3, 1, 1, 1),
                          (4, 4, 4, 3, 3, 3, 1, 1, 1), True, 96)


def wheel_cleanup(report: bytes, *, byte_234=None) -> bytes:
    """The wheel-side clean-up observed on the GTS, for the simulated device."""
    result = bytearray(report)
    for offset in rl.GTS.unused_bindings:
        result[offset] = 0
    for offset in range(58, 81):
        result[offset] = rl._led_rule(result[offset])
    for offset in range(171, 231):
        result[offset] = rl._matrix_rule(result[offset])
    if result[233] > 100:
        result[233] = 0x32
    if byte_234 is not None:
        result[234] = byte_234(result)
    return bytes(result)


class LightingTest(unittest.TestCase):
    def setUp(self):
        rim_detection.set_live_state(rim_detection.describe(5))  # simulated GTS rim
        self.addCleanup(rim_detection.set_live_state, None)
        lighting._first_run_backups.clear()
        stack = ExitStack()
        self.addCleanup(stack.close)
        config = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, {"XDG_CONFIG_HOME": config, "XDG_RUNTIME_DIR": config}))
        self.selected = stack.enter_context(patch.object(wheelbase, "select_wheel", return_value=PROFILE))
        stack.enter_context(patch.object(wheelbase, "_same_node", return_value=True))
        stack.enter_context(patch.object(wheelbase, "ioctl", side_effect=self.base_ioctl))
        stack.enter_context(patch.object(lighting, "ioctl", side_effect=self.lighting_ioctl))
        self.simpro = stack.enter_context(patch.object(lighting, "_check_simpro_closed"))
        self.sleep = stack.enter_context(patch.object(lighting, "sleep"))
        self.real_open, self.real_close, self.real_fstat = os.open, os.close, os.fstat
        stack.enter_context(patch.object(os, "open", side_effect=self.open_file))
        stack.enter_context(patch.object(os, "close", side_effect=self.close_file))
        stack.enter_context(patch.object(os, "fstat", side_effect=self.stat_file))

        self.opens = []
        self.node_inode = 27
        self.status = bytearray(64)
        self.status[:2] = b"\x81\x06"
        self.status[6] = 0x03
        pack_into("<H", self.status, 58, 18195)
        self.profile = bytearray(LIVE)
        self.get_count = 241
        self.gets = 0
        self.writes = []
        self.emulate_write = True
        self.cleanup = lambda report: wheel_cleanup(report)
        self.unstable = False
        self.tamper = None          # called with the written image; returns what the wheel keeps
        self.incomplete_write = None
        self.backups = lighting.backup_directory()

    # ---- simulated device ----------------------------------------------------

    def open_file(self, path, flags, *args, **kwargs):
        if path == PROFILE.raw_path:
            self.opens.append(flags & os.O_ACCMODE)
            return RAW_FD
        return self.real_open(path, flags, *args, **kwargs)

    def close_file(self, fd):
        if fd != RAW_FD:
            self.real_close(fd)

    def stat_file(self, fd):
        if fd == RAW_FD:
            return SimpleNamespace(st_dev=1, st_ino=self.node_inode, st_rdev=2)
        return self.real_fstat(fd)

    def base_ioctl(self, fd, request, data, mutate=None):
        self.assertEqual(fd, RAW_FD)
        if request == 0x80084803:
            return pack("=Ihh", *HID_USB_ALPHA)
        self.assertEqual(request, 0xC0404807)
        self.assertTrue(mutate)
        data[:] = self.status
        return len(data)

    def lighting_ioctl(self, fd, request, data, mutate):
        self.assertEqual(fd, RAW_FD)
        self.assertTrue(mutate)
        if request == 0xC0F14807:
            self.assertEqual(data, b"\x90" + bytes(240))
            data[:] = self.profile
            self.gets += 1
            if self.unstable and self.gets % 2 == 0:
                data[80] ^= 1
            return self.get_count
        self.assertEqual(request, 0xC03E4806)
        self.assertEqual(len(data), 62)
        self.writes.append(bytes(data))
        if len(self.writes) == self.incomplete_write:
            return 61
        if self.emulate_write and data[1] == 3:
            written = b"\x90" + b"".join(packet[2:] for packet in self.writes[-4:])
            kept = self.cleanup(written)
            if self.tamper is not None:
                kept = self.tamper(kept)
            self.profile[:] = kept
        return len(data)

    def written_images(self):
        """One image per complete send; each send repeats the same four parts three times."""
        images = []
        for start in range(0, len(self.writes) - len(self.writes) % 12, 12):
            sends = [b"\x90" + b"".join(packet[2:] for packet in self.writes[i:i + 4])
                     for i in range(start, start + 12, 4)]
            self.assertEqual(len(set(sends)), 1)
            images.append(sends[0])
        return images

    def confirmed(self):
        return lighting.confirm_wheel(lighting.read_lighting())

    # ---- structure and identity ------------------------------------------------

    def test_fixtures_differ_only_in_bytes_the_wheel_cleans_up(self):
        self.assertEqual(rl.check_profile(LIVE, rl.GTS), [])
        self.assertEqual(rl.check_profile(LEFTOVERS, rl.GTS), [])
        changed = [offset for offset in range(241) if LEFTOVERS[offset] != LIVE[offset]]
        self.assertEqual(len(changed), 51)
        self.assertTrue(all(offset not in rl.decoded_offsets(rl.GTS) for offset in changed))
        # Every change is the documented clean-up or byte 235 (opaque, flips on its own).
        self.assertEqual(rl.readback_mismatches(rl.GTS, LEFTOVERS, LEFTOVERS, LIVE), [])

    def test_live_profile_reads_without_any_enrollment(self):
        snapshot = lighting.read_lighting()
        self.assertEqual(self.writes, [])
        self.assertEqual(set(self.opens), {os.O_RDONLY})
        self.assertEqual(snapshot.brightness, 0)   # 231=00 while 234=01 no longer blocks
        self.assertEqual(snapshot.rpm_thresholds, (84, 86, 89, 91, 92, 93, 94, 96, 96))
        self.assertEqual(snapshot.rpm_redline, 96)
        self.assertEqual({name: (s.color, s.effect) for name, s in zip(lighting.BUTTON_CHOICES, snapshot.buttons)}, {
            "B1": ("Yellow", "Traction Control"), "B2": ("Red", "Traction Control"), "B3": ("Cyan", "Flag"),
            "B4": ("Blue", "Pit Limiter"), "B5": ("Green", "ABS"), "B6": ("Orange", "Static"),
            "B7": ("Blue", "Static"),
        })
        self.assertEqual(snapshot.rpm_colors, (4, 4, 4, 3, 3, 3, 1, None, None))
        self.assertEqual(snapshot.rpm_redline_colors, (4, 4, 4, 3, 3, 3, 1, 1, 1))
        self.assertTrue(snapshot.rpm_redline_enabled)
        self.assertFalse(snapshot.rpm_palette_editable)

    def test_structural_failures_stay_read_only_and_name_the_field(self):
        cases = (
            (lambda p: p.__setitem__(43, 101), "RPM stage 3 threshold (byte 43) is 0x65; expected 0-100"),
            (lambda p: p.__setitem__(45, 50), "RPM stage 5 threshold (byte 45) is 0x32; expected at least"),
            (lambda p: p.__setitem__(50, 90), "Redline threshold (byte 50) is 0x5a"),
            (lambda p: p.__setitem__(52, 0x16), "B2 lighting (byte 52) is 0x16; expected colour 1-9 and effect 0-5"),
            (lambda p: p.__setitem__(53, 0xa0), "B3 lighting (byte 53) is 0xa0"),
            (lambda p: p.__setitem__(95, 0x07), "RPM LED 2 stage 4 cell (byte 95) is 0x07"),
            (lambda p: p.__setitem__(231, 101), "Brightness (byte 231) is 0x65; expected 0-100"),
            (lambda p: p.__setitem__(19, 0x00), "GTS identity entry (byte 19) is 0x00; expected 0x12"),
        )
        for change, message in cases:
            with self.subTest(message=message):
                self.profile[:] = LIVE
                change(self.profile)
                with self.assertRaises(lighting.ProfileCheckError) as caught:
                    lighting.read_lighting()
                self.assertIn(message, str(caught.exception))
                self.assertIn("Save a profile capture", str(caught.exception))
                capture = caught.exception.capture
                self.assertEqual(bytes.fromhex(capture["raw_hex"]), bytes(self.profile))
                self.assertEqual(capture["rim_code"], 5)
                self.assertTrue(any(message in problem for problem in capture["problems"]))
        self.assertEqual(self.writes, [])
        self.assertFalse(self.backups.exists())

    def test_opaque_bytes_are_not_checked(self):
        for offset in (8, 24, 33, 40, 58, 80, 171, 230, 232, 233, 234, 235, 236, 240):
            self.profile[offset] = 0xff
        self.assertEqual(rl.check_profile(bytes(self.profile), rl.GTS), [])
        self.assertEqual(lighting.read_lighting().brightness, 0)

    def test_rim_identity_comes_from_the_rim_code(self):
        for state, message in ((rim_detection.describe(6), "needs a capture"), (rim_detection.NO_RIM, "No rim"),
                               (rim_detection.describe(1), "not confirmed")):
            with self.subTest(state=state.name):
                rim_detection.set_live_state(state)
                with self.assertRaisesRegex(rim_detection.RimMismatch, message):
                    lighting.read_lighting()
        # A tier A rim is read with its own table: the GTS profile fails the FX checks (read-only).
        rim_detection.set_live_state(rim_detection.describe(2))
        with self.assertRaises(lighting.ProfileCheckError) as caught:
            lighting.read_lighting()
        self.assertIn("FX lighting is read-only", str(caught.exception))
        with self.assertRaisesRegex(rim_detection.RimMismatch, "FX, not GTS"):
            lighting.check_live_profile(bytes(self.profile))
        self.assertEqual(self.writes, [])

    def test_rim_seen_before_a_reconnect_does_not_vouch_for_the_new_connection(self):
        rim_detection.set_live_state(rim_detection.describe(5), (1, self.node_inode, 2))
        self.confirmed()
        # Replugged (perhaps with another rim): the hidraw node is new, and nothing has been read from it.
        self.node_inode += 1
        with patch.object(rim_detection, "probe_rim", return_value=None) as probe:
            with self.assertRaisesRegex(rim_detection.RimMismatch, "Couldn't detect the mounted rim"):
                lighting.read_lighting()
        probe.assert_called_once_with()
        self.assertEqual(self.writes, [])

        def fresh_fx():
            state = rim_detection.describe(2)
            rim_detection.set_live_state(state, (1, self.node_inode, 2))
            return state

        rim_detection.set_live_state(rim_detection.describe(5), (1, self.node_inode - 1, 2))
        with patch.object(rim_detection, "probe_rim", side_effect=fresh_fx):
            with self.assertRaisesRegex(rim_detection.RimMismatch, "FX, not GTS"):
                lighting.read_lighting(rl.GTS)
        self.assertEqual(self.writes, [])

        rim_detection.set_live_state(rim_detection.describe(5), (1, self.node_inode, 2))
        self.assertEqual(lighting.read_lighting().brightness, 0)

    def test_capture_profile_returns_raw_and_decoded_fields_without_a_serial(self):
        capture = lighting.capture_profile(bytes(self.profile))
        self.assertEqual(capture["raw_hex"], LIVE.hex())
        self.assertEqual(capture["decoded"]["brightness"], 0)
        self.assertEqual(capture["decoded"]["buttons"]["B4"], {"color": "Blue", "effect": "Pit Limiter"})
        self.assertEqual(capture["problems"], [])
        self.assertNotIn("firmware", json.dumps(capture["decoded"]))
        self.assertNotIn(SERIAL, json.dumps(capture))
        self.assertEqual(lighting.capture_profile()["raw_hex"], LIVE.hex())   # reads the wheel once
        self.assertEqual(self.writes, [])

    # ---- first run and the per-wheel record --------------------------------------

    def test_first_run_backs_up_previews_and_needs_confirmation(self):
        snapshot = lighting.read_lighting()
        self.assertTrue(snapshot.first_run)
        self.assertEqual(snapshot.backup.read_bytes(), LIVE)
        self.assertEqual(snapshot.backup.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("firmware", lighting.describe_preview(snapshot).lower())
        self.assertIn(str(snapshot.backup), lighting.describe_preview(snapshot))
        with self.assertRaisesRegex(ValueError, "Confirm the lighting preview"):
            lighting.apply_lighting(snapshot, brightness=10)
        self.assertEqual(self.writes, [])
        self.assertFalse(lighting.wheel_records_path().exists())
        # A repeated first-run read of the same bytes does not pile up backups.
        self.assertIsNone(lighting.read_lighting().backup)
        self.assertEqual(len(list(self.backups.iterdir())), 1)

        confirmed = lighting.confirm_wheel(snapshot)
        self.assertFalse(confirmed.first_run)
        record = lighting.wheel_records_path()
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        text = record.read_text(encoding="utf-8")
        self.assertNotIn(SERIAL, text)
        key = lighting.wheel_key(PROFILE, 5)
        self.assertIn(key, json.loads(text)["wheels"])
        self.assertNotEqual(key, lighting.wheel_key(replace(PROFILE, usb_serial="OTHER"), 5))
        again = lighting.read_lighting()
        self.assertFalse(again.first_run)
        self.assertEqual(again.changed_since_last_seen, ())

    def test_changes_since_last_seen_are_informational(self):
        self.confirmed()
        self.profile[231] = 40
        self.profile[85] = 0x55
        snapshot = lighting.read_lighting()
        self.assertEqual(snapshot.changed_since_last_seen, ("RPM colors", "brightness"))
        self.assertEqual(lighting.read_lighting().changed_since_last_seen, ())
        edited = lighting.apply_lighting(snapshot, brightness=41)
        self.assertEqual(edited.brightness, 41)
        self.assertEqual(lighting.read_lighting().changed_since_last_seen, ())
        lighting.wheel_records_path().write_text("not json", encoding="utf-8")
        self.assertTrue(lighting.read_lighting().first_run)   # a damaged record only repeats the preview

    # ---- legacy migration -----------------------------------------------------------

    def test_legacy_enrollment_is_moved_into_backups_and_never_deleted(self):
        legacy = lighting.enrollment_path()
        legacy.parent.mkdir(parents=True)
        legacy.write_text("v2 " + "ab" * 32 + "\n", encoding="ascii")
        legacy.chmod(0o600)
        snapshot = lighting.read_lighting()
        self.assertFalse(legacy.exists())
        moved = sorted(self.backups.glob("legacy-enrollment-*.sha256"))
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0].read_text(encoding="ascii"), "v2 " + "ab" * 32 + "\n")
        self.assertTrue(snapshot.first_run)

    def write_journal(self, palette, thresholds, prefix="v4 "):
        legacy = lighting.enrollment_path()
        legacy.parent.mkdir(parents=True, exist_ok=True)
        state = {"thresholds": list(thresholds), "widths": list(palette.widths), "normal": list(palette.normal),
                 "redline": list(palette.redline), "enabled": palette.enabled, "threshold": palette.threshold}
        legacy.write_text(prefix + json.dumps({"digest": "0" * 64, "states": [state]}) + "\n", encoding="ascii")
        legacy.chmod(0o600)

    def test_matching_palette_journal_seeds_the_editor(self):
        self.write_journal(LIVE_PALETTE, tuple(LIVE[41:50]))
        snapshot = self.confirmed()
        self.assertEqual(snapshot.rpm_colors, LIVE_PALETTE.normal)
        self.assertTrue(snapshot.rpm_palette_editable)
        self.assertFalse(lighting.enrollment_path().exists())
        # With the full layout the redline can be switched off and the matrix is re-rendered.
        edited = lighting.apply_lighting(snapshot, rpm_redline_enabled=False)
        self.assertEqual(bytes(self.profile[81:171]),
                         render_matrix(replace(LIVE_PALETTE, enabled=False), snapshot.rpm_thresholds))
        self.assertFalse(edited.rpm_redline_enabled)
        self.assertEqual(edited.rpm_colors, LIVE_PALETTE.normal)
        restored = lighting.apply_lighting(edited, rpm_redline_enabled=True)
        self.assertEqual(bytes(self.profile[81:171]), LIVE[81:171])
        self.assertTrue(restored.rpm_redline_enabled)

    def test_hidden_colours_from_a_seed_are_kept_without_a_device_write(self):
        self.write_journal(LIVE_PALETTE, tuple(LIVE[41:50]))
        snapshot = self.confirmed()
        normal = snapshot.rpm_colors[:7] + (5, 6)     # LEDs 8 and 9 only flash right now
        edited = lighting.apply_lighting(snapshot, rpm_colors=normal)
        self.assertEqual(self.writes, [])
        self.assertEqual(edited.rpm_colors, normal)
        self.assertEqual(lighting.read_lighting().rpm_colors, normal)   # from the wheel record
        off = lighting.apply_lighting(edited, rpm_redline_enabled=False)
        self.assertEqual(bytes(self.profile[151:171]), b"\x55" * 3 + b"\x95" * 7 + b"\x65" * 3 + b"\x95" * 7)
        self.assertEqual(off.rpm_colors, normal)

    def test_unmatched_palette_journal_is_ignored(self):
        self.write_journal(replace(LIVE_PALETTE, normal=(5,) * 9), tuple(LIVE[41:50]), prefix="v3 ")
        snapshot = self.confirmed()
        self.assertEqual(snapshot.rpm_colors, (4, 4, 4, 3, 3, 3, 1, None, None))
        self.assertFalse(snapshot.rpm_palette_editable)
        with self.assertRaisesRegex(ValueError, "redline layout cannot change"):
            lighting.apply_lighting(snapshot, rpm_redline_enabled=False)
        with self.assertRaisesRegex(ValueError, "does not show that normal color"):
            lighting.apply_lighting(snapshot, rpm_colors=(4, 4, 4, 3, 3, 3, 1, 5, None))
        self.assertEqual(self.writes, [])

    # ---- read-modify-write -------------------------------------------------------------

    def test_brightness_edit_writes_231_only_and_keeps_234_as_read(self):
        snapshot = self.confirmed()
        edited = lighting.apply_lighting(snapshot, brightness=20)
        (written,) = self.written_images()
        expected = bytearray(LIVE)
        expected[231] = 20
        self.assertEqual(written, bytes(expected))   # 234 stays 0x01, every other byte as read
        self.assertEqual(edited.brightness, 20)
        self.assertEqual(len(self.writes), 12)
        backups = [path for path in self.backups.iterdir() if path.suffix == ".bin"]
        self.assertEqual(sorted(path.read_bytes() for path in backups), [LIVE, LIVE])  # first run + before write

    def test_byte_234_may_follow_brightness_or_reset_after_a_write(self):
        for name, rule in (("mirror", lambda report: report[231]), ("reset", lambda report: 1),
                           ("zero-is-not-documented", lambda report: 0x00)):
            with self.subTest(rule=name):
                self.profile[:] = LIVE
                self.writes.clear()
                self.cleanup = lambda report, rule=rule: wheel_cleanup(report, byte_234=rule)
                snapshot = self.confirmed()
                if name == "zero-is-not-documented":
                    with self.assertRaisesRegex(OSError, "byte 234 changed from 0x01 to 0x00.*restored and verified"):
                        lighting.apply_lighting(snapshot, brightness=30)
                    self.assertEqual(self.profile[231], 0)
                else:
                    self.assertEqual(lighting.apply_lighting(snapshot, brightness=30).brightness, 30)

    def test_button_colour_change_and_restore(self):
        snapshot = self.confirmed()
        b1 = snapshot.buttons[0]
        changed = lighting.apply_lighting(snapshot, buttons={"B1": lighting.ButtonLighting("Purple", b1.effect)})
        self.assertEqual(self.profile[51], 0x72)
        expected = bytearray(LIVE)
        expected[51] = 0x72
        self.assertEqual(bytes(self.profile), bytes(expected))
        restored = lighting.apply_lighting(changed, buttons={"B1": b1})
        self.assertEqual(bytes(self.profile), LIVE)
        self.assertEqual(restored.buttons, snapshot.buttons)
        b4 = lighting.apply_color(restored, "Red")
        self.assertEqual((self.profile[54], b4.color, b4.effect), (0x13, "Red", "Pit Limiter"))

    def test_opaque_bytes_come_from_the_fresh_read(self):
        self.profile[:] = LEFTOVERS
        self.profile[235] = 0x31            # SimPro leftovers on verified firmware
        snapshot = self.confirmed()
        # The wheel cleans up between the read and the apply: still the same decoded fields.
        self.profile[:] = wheel_cleanup(bytes(self.profile))
        fresh = bytes(self.profile)
        lighting.apply_lighting(snapshot, brightness=5)
        (written,) = self.written_images()
        self.assertEqual([i for i in range(241) if written[i] != fresh[i]], [231])
        # A decoded field that changed since the read is stale.
        self.profile[41] = 80
        with self.assertRaisesRegex(ValueError, "profile changed"):
            lighting.apply_lighting(snapshot, brightness=6)

    def test_threshold_and_redline_edits_keep_the_matrix_when_the_layout_does_not_move(self):
        snapshot = self.confirmed()
        thresholds = (80,) + snapshot.rpm_thresholds[1:7] + (97, 97)
        edited = lighting.apply_lighting(snapshot, rpm_thresholds=thresholds, rpm_redline_threshold=97)
        self.assertEqual(tuple(self.profile[41:51]), thresholds + (97,))
        self.assertEqual(bytes(self.profile[81:171]), LIVE[81:171])
        with self.assertRaisesRegex(ValueError, "order and ties, including the redline"):
            lighting.apply_lighting(edited, rpm_redline_threshold=96)

    def test_visible_rpm_colours_change_only_their_colour_nibble(self):
        snapshot = self.confirmed()
        normal = (5,) + snapshot.rpm_colors[1:]
        redline = snapshot.rpm_redline_colors[:8] + (7,)
        edited = lighting.apply_lighting(snapshot, rpm_colors=normal, rpm_redline_colors=redline)
        expected = bytearray(LIVE)
        expected[84:91] = b"\x55" * 7          # LED 1 normal cells, effect 5 kept
        expected[161:164] = b"\x7d" * 3        # LED 9 redline cells, flash bit and effect kept
        self.assertEqual(bytes(self.profile), bytes(expected))
        self.assertEqual(edited.rpm_colors, normal)
        self.assertEqual(edited.rpm_redline_colors, redline)

    def test_same_values_and_invalid_values_do_not_write(self):
        snapshot = self.confirmed()
        self.assertIs(lighting.apply_lighting(snapshot, brightness=0, color="Blue"), snapshot)
        for kwargs in ({"color": "Pink"}, {"effect": "Boost"}, {"brightness": 101}, {"brightness": True},
                       {"rpm_colors": (0,) * 9}, {"rpm_redline_threshold": 101},
                       {"buttons": {"B8": lighting.ButtonLighting("Red", "Static")}}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                lighting.apply_lighting(snapshot, **kwargs)
        self.assertEqual(self.writes, [])

    # ---- readback and restore -------------------------------------------------------------

    def test_readback_tolerates_the_documented_cleanup(self):
        self.profile[:] = LEFTOVERS
        self.profile[235] = 0x31
        snapshot = self.confirmed()
        lighting.apply_lighting(snapshot, buttons={"B2": lighting.ButtonLighting("White", "Static")})
        self.assertEqual(len(self.writes), 12)     # cleaned-up opaque bytes did not trigger a restore
        self.assertNotEqual(self.written_images()[0], bytes(self.profile))
        self.assertEqual(self.profile[52], 0x80)

    def test_live_235_zero_fixture_is_editable(self):
        self.assertEqual(LIVE_235_ZERO[235], 0x00)
        self.assertEqual(rl.check_profile(LIVE_235_ZERO, rl.GTS), [])
        self.profile[:] = LIVE_235_ZERO
        snapshot = self.confirmed()      # the live read is accepted and decodes
        self.assertEqual(self.writes, [])
        self.assertEqual(len(snapshot.buttons), 7)
        self.profile[:] = LIVE_235_ZERO
        self.cleanup = lambda report: report
        WHITE = lighting.ButtonLighting("White", "Static")
        snapshot = self.confirmed()
        lighting.apply_lighting(snapshot, buttons={"B1": WHITE})
        for image in self.written_images():
            self.assertEqual(image[233:236], LIVE_235_ZERO[233:236])
            self.assertEqual([i for i in range(1, 241) if image[i] != LIVE_235_ZERO[i]], [51])
        self.assertEqual(self.profile[51], 0x80)

    def test_live_235_zero_edits_work_and_layout_changes_are_refused(self):
        # The wheel rewrote its thresholds without re-rendering the matrix; that is not a layout change.
        self.profile[:] = LIVE_235_ZERO
        self.cleanup = lambda report: report
        snapshot = self.confirmed()
        self.assertFalse(snapshot.rpm_palette_editable)
        self.assertEqual(snapshot.rpm_thresholds, (84, 84, 86, 89, 91, 92, 93, 94, 96))
        changed = lighting.apply_lighting(snapshot, buttons={"B1": lighting.ButtonLighting("White", "Static")})
        self.assertEqual(self.profile[51], 0x80)
        self.assertEqual(self.profile[81:171], LIVE_235_ZERO[81:171])
        lighting.apply_lighting(changed, brightness=40)
        self.assertEqual(self.profile[231], 40)
        self.assertEqual(self.profile[233:236], LIVE_235_ZERO[233:236])
        # Equal thresholds stay equal: moving a tied pair together keeps the layout.
        snapshot = self.confirmed()
        lighting.apply_lighting(snapshot, rpm_thresholds=(83, 83) + snapshot.rpm_thresholds[2:])
        self.assertEqual(tuple(self.profile[41:43]), (83, 83))
        self.writes.clear()
        before = bytes(self.profile)
        snapshot = self.confirmed()
        for kwargs, message in (({"rpm_redline_enabled": False}, "redline layout cannot change"),
                                ({"rpm_redline_threshold": 90}, "Keep the existing RPM threshold order"),
                                ({"rpm_thresholds": (83, 84) + snapshot.rpm_thresholds[2:]},
                                 "Keep the existing RPM threshold order")):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, message):
                lighting.apply_lighting(snapshot, **kwargs)
        self.assertEqual(self.writes, [])
        self.assertEqual(bytes(self.profile), before)

    def test_bytes_233_to_235_are_preserved_and_may_flip_between_reads(self):
        self.profile[:] = LIVE_235_ZERO
        self.cleanup = lambda report: report
        WHITE = lighting.ButtonLighting("White", "Static")
        snapshot = self.confirmed()
        reads = []
        real = self.lighting_ioctl

        def flipping(fd, request, data, mutate):
            result = real(fd, request, data, mutate)
            if request == 0xC0F14807:
                reads.append(1)
                data[235] = 0x31 if len(reads) % 2 else 0x00   # differs on every read
            return result

        with patch.object(lighting, "ioctl", side_effect=flipping):
            result = lighting.apply_lighting(snapshot, buttons={"B1": WHITE})
        self.assertEqual(result.buttons[0], WHITE)
        for image in self.written_images():
            self.assertIn(image[235], (0x00, 0x31))
            self.assertEqual(image[233:235], LIVE_235_ZERO[233:235])
        # A change to 235 right after the write is allowed; a decoded change still restores.
        self.writes.clear()
        self.profile[:] = LIVE_235_ZERO
        self.tamper = lambda report: report[:235] + b"\x31" + report[236:] if report[51] == 0x80 else report
        lighting.apply_lighting(self.confirmed(), buttons={"B1": WHITE})
        self.assertEqual((self.profile[51], self.profile[235]), (0x80, 0x31))
        self.profile[:] = LIVE_235_ZERO
        snapshot = self.confirmed()

        def decoded_change(report):
            changed = bytearray(report)
            changed[235], changed[42] = 0x31, changed[42] + 1
            return bytes(changed) if report[51] == 0x80 else report

        self.tamper = decoded_change
        with self.assertRaisesRegex(OSError, "did not confirm.*restored and verified"):
            lighting.apply_lighting(snapshot, buttons={"B1": WHITE})
        self.assertEqual(bytes(self.profile), LIVE_235_ZERO)

    def test_failed_readback_restores_the_backup_and_verifies_it(self):
        snapshot = self.confirmed()
        for name, tamper in (("decoded", lambda r: r[:41] + b"\x00" + r[42:]),
                             ("opaque", lambda r: r[:236] + b"\x07" + r[237:])):
            with self.subTest(change=name):
                self.writes.clear()
                self.tamper = lambda report, tamper=tamper: tamper(report) if report[231] == 50 else report
                with self.assertRaisesRegex(OSError, "did not confirm.*restored and verified.*backup: .*\\.bin"):
                    lighting.apply_lighting(snapshot, brightness=50)
                images = self.written_images()
                self.assertEqual(images[-1], LIVE)            # the restore sent the before-change report
                self.assertEqual(bytes(self.profile), LIVE)
        self.tamper = lambda report: report[:236] + b"\x07" + report[237:]
        with self.assertRaisesRegex(OSError, "restore could not be verified"):
            lighting.apply_lighting(snapshot, brightness=50)

    def test_short_write_stops_without_sending_later_parts_or_restoring(self):
        snapshot = self.confirmed()
        self.incomplete_write = 2
        with self.assertRaisesRegex(OSError, "Incomplete GTS lighting write.*backup"):
            lighting.apply_lighting(snapshot, brightness=1)
        self.assertEqual(len(self.writes), 2)

    def test_backup_failure_cancels_the_write(self):
        snapshot = self.confirmed()
        with patch.object(lighting, "save_gts_report_backup", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                lighting.apply_lighting(snapshot, brightness=1)
        self.assertEqual(self.writes, [])

    def test_backup_directory_must_be_private(self):
        snapshot = self.confirmed()
        self.backups.chmod(0o755)
        with self.assertRaisesRegex(OSError, "must be private"):
            lighting.apply_lighting(snapshot, brightness=1)
        self.assertEqual(self.writes, [])

    def test_report_changed_while_saving_backup_cancels_write(self):
        snapshot = self.confirmed()
        real = lighting.save_gts_report_backup

        def save_then_change(directory, report):
            path = real(directory, report)
            self.profile[240] ^= 1
            return path

        with patch.object(lighting, "save_gts_report_backup", side_effect=save_then_change):
            with self.assertRaisesRegex(ValueError, "changed while saving the backup"):
                lighting.apply_lighting(snapshot, brightness=1)
        self.assertEqual(self.writes, [])

    # ---- device guards ----------------------------------------------------------------------

    def test_short_or_unstable_profile_never_writes(self):
        self.get_count = 240
        with self.assertRaisesRegex(OSError, "Incomplete"):
            lighting.read_lighting()
        self.get_count = 241
        self.unstable = True
        with self.assertRaisesRegex(OSError, "changing"):
            lighting.read_lighting()
        self.assertEqual(self.writes, [])

    def test_firmware_device_and_rim_are_rechecked_before_writing(self):
        snapshot = self.confirmed()
        pack_into("<H", self.status, 58, 18194)
        with self.assertRaisesRegex(ValueError, "firmware v195"):
            lighting.apply_lighting(snapshot, brightness=1)
        pack_into("<H", self.status, 58, 18195)
        self.node_inode = 28
        with self.assertRaisesRegex(ValueError, "changed"):
            lighting.apply_lighting(snapshot, brightness=1)
        self.node_inode = 27
        rim_detection.set_live_state(rim_detection.describe(4))
        with self.assertRaisesRegex(rim_detection.RimMismatch, "not GTS"):
            lighting.apply_lighting(snapshot, brightness=1)
        rim_detection.set_live_state(rim_detection.describe(5))
        self.selected.return_value = replace(PROFILE, usb_serial="OTHER-WHEEL")
        with self.assertRaisesRegex(ValueError, "changed"):
            lighting.apply_lighting(snapshot, brightness=1)
        self.assertEqual(self.writes, [])

    def test_bridge_lock_blocks_read_and_simpro_blocks_write(self):
        snapshot = self.confirmed()
        with reserve_wheel_access():
            with self.assertRaises(OSError):
                lighting.read_lighting()
        self.simpro.side_effect = ValueError("Close SimPro completely")
        with self.assertRaisesRegex(ValueError, "Close SimPro"):
            lighting.apply_lighting(snapshot, brightness=1)
        self.assertEqual(self.writes, [])

    def test_nondefault_base_smoothness_allows_lighting_on_verified_usb_revision(self):
        self.status[6] = 0x05
        self.assertEqual(lighting.read_lighting().brightness, 0)


class SimProListenerTest(unittest.TestCase):
    def test_only_tcp_listeners_that_include_loopback_block_known_ports(self):
        header = "  sl  local_address rem_address st\n"
        for address, port, state, blocked in (
            ("0100007F", 4010, "0A", True),
            ("00000000", 56789, "0A", True),
            ("00000000000000000000000001000000", 4010, "0A", True),
            ("0000000000000000FFFF00000100007F", 56789, "0A", True),
            ("00000000000000000000000000000000", 4010, "0A", True),
            ("0100A8C0", 4010, "0A", False),
            ("0100007F", 4011, "0A", False),
            ("0100007F", 4010, "06", False),
        ):
            row = f"0: {address}:{port:04X} {address}:0000 {state}\n"
            table = "tcp" if len(address) == 8 else "tcp6"

            def connections(path, **_):
                return StringIO(header + (row if path.name == table else ""))

            with self.subTest(address=address, port=port, state=state), patch.object(Path, "open", connections):
                if blocked:
                    with self.assertRaisesRegex(ValueError, "Close SimPro completely"):
                        lighting._check_simpro_closed()
                else:
                    lighting._check_simpro_closed()


if __name__ == "__main__":
    unittest.main()
