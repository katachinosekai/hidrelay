"""Exercise Alpha Ultimate feature reports without opening a wheelbase."""

from contextlib import ExitStack
from dataclasses import replace
import os
from pathlib import Path
from struct import pack, pack_into
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from alpha_profile import DESCRIPTOR_SHA256, HID_USB_ALPHA, WheelProfile
from bridge_state import reserve_bridge
import wheelbase_settings as settings
import wheelbase_backups as backups


PROFILE = WheelProfile(
    model="Alpha Ultimate", event_path=Path("/dev/input/event8"), raw_path=Path("/dev/hidraw5"),
    usb_path=Path("/sys/devices/alpha"), usb_inode=120, descriptor_sha256=DESCRIPTOR_SHA256,
    usb_revision="0210", output_matches=True,
)
RAW_FD, EVENT_FD = 150, 151


class SimulatedSettingsDevice(unittest.TestCase):
    """Simulated hidraw feature reports shared by the settings checks."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        runtime = stack.enter_context(tempfile.TemporaryDirectory())
        config = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, {"XDG_RUNTIME_DIR": runtime, "XDG_CONFIG_HOME": config}))
        self.profile = stack.enter_context(patch.object(settings, "select_wheel", return_value=PROFILE))
        # Mock only device calls so bridge_state can use the real runtime lock.
        device_os = SimpleNamespace(**vars(os))
        stack.enter_context(patch.object(settings, "os", device_os))
        self.open = stack.enter_context(patch.object(device_os, "open", side_effect=self.open_device))
        self.close = stack.enter_context(patch.object(device_os, "close"))
        self.same_node = stack.enter_context(patch.object(settings, "_same_node", return_value=True))
        stack.enter_context(patch.object(settings, "ioctl", side_effect=self.feature_report))
        stack.enter_context(patch.object(settings, "sleep"))
        stack.enter_context(patch.object(settings._input, "ioctl_devinfo", return_value=(
            *HID_USB_ALPHA, 0, "SIMAGIC SIMAGIC Alpha Ultimate", "", ""
        )))
        self.axis = stack.enter_context(patch.object(settings._input, "ioctl_EVIOCGABS", return_value=(
            32017, 0, 65535, 0, 4095, 0
        )))
        self.status = bytearray(64)
        self.status[:24] = bytes.fromhex("8106 8403 6400 03190020000a 64646464 8403 090901b20064")
        self.status[47:53] = bytes.fromhex("ff d4e500f600")
        self.status[55] = 60
        pack_into("<H", self.status, 58, 18195)
        self.get_count = 64
        self.writes = []
        self.raw_identity = HID_USB_ALPHA
        self.emulate_write = True
        self.change_other_setting = False
        self.incomplete_write = None

    def open_device(self, path, _flags):
        return {PROFILE.raw_path: RAW_FD, PROFILE.event_path: EVENT_FD}[path]

    def feature_report(self, fd, request, data, mutate=None):
        self.assertEqual(fd, RAW_FD)
        if request == 0x80084803:
            self.assertEqual(data, bytes(8))
            return pack("=Ihh", *self.raw_identity)
        self.assertEqual(len(data), 64)
        self.assertTrue(mutate)
        if request == 0xC0404807:
            self.assertEqual(data, b"\x81" + bytes(63))
            data[:] = self.status
            return self.get_count
        self.assertEqual(request, 0xC0404806)
        self.writes.append(bytes(data))
        if len(self.writes) == self.incomplete_write:
            return 63
        if self.emulate_write:
            if data[:2] == b"\x80\x01":
                self.status[2:16] = data[2:16]
            elif data[:2] == b"\x80\x02":
                self.status[16:24] = data[2:10]
            else:
                # As observed on the Alpha Ultimate: the 80 04 frame mirrors status
                # bytes 46..59. Byte 46 and the high nibble of 57 are not taken from it.
                self.assertEqual(data[:2], b"\x80\x04")
                self.assertEqual(data[16:], bytes(48))
                self.status[47:57] = data[3:13]
                self.status[57] = (self.status[57] & 0xF0) | (data[13] & 0x0F)
        if self.change_other_setting:
            self.status[10] += 1
        maximum = int.from_bytes(self.status[2:4], "little")
        lock = int.from_bytes(self.status[16:18], "little")
        self.assertLessEqual(lock, maximum)
        return len(data)


class WheelbaseSettingsTest(SimulatedSettingsDevice):
    def test_read_opens_read_only_and_decodes_device_firmware(self):
        snapshot = settings.read_settings()
        self.assertEqual((snapshot.model, snapshot.firmware), ("Alpha Ultimate", "v195"))
        self.assertEqual(snapshot.values, {
            "max_angle": 900, "ff_strength": 100, "max_torque": 100, "smoothness": 3,
            "feedback_frequency": 9, "wheel_rotation_speed": 25,
            "mechanical_centering": 0, "mechanical_damper": 32, "center_damper": 0,
            "mechanical_friction": 10, "game_centering": 100, "game_inertia": 100,
            "game_damper": 100, "game_friction": 100, "angle_lock": 900,
            "feedback_detail": 9, "angle_lock_strength": 1, "mechanical_inertia": 0,
            "filter_level": 0,
        })
        self.assertEqual(snapshot.wheel_channel, 60)
        self.assertTrue(snapshot.writable)
        self.assertEqual(self.open.call_args.args[1] & os.O_ACCMODE, os.O_RDONLY)
        self.close.assert_called_once_with(RAW_FD)
        self.assertEqual(self.writes, [])

    def test_model_comes_from_version_word_bands(self):
        for word, name in ((1, "Alpha Mini"), (5999, "Alpha Mini"), (6195, "Alpha"),
                           (7001, "Alpha Mini"), (9999, "Alpha Ultimate"), (12001, "Alpha Mini"),
                           (16001, "Alpha"), (17999, "Alpha Mini"), (18195, "Alpha Ultimate")):
            self.assertEqual(settings.model_from_version_word(word), name, word)
        for word in (0, 0xFFFF):
            self.assertIsNone(settings.model_from_version_word(word))
        self.assertEqual(settings.read_settings().firmware_model, "Alpha Ultimate")

    def test_apply_writes_one_report_preserving_unrelated_fields(self):
        initial = settings.read_settings()

        def verify_backup_before_write(fd, request, data, mutate=None):
            if request == settings._HIDIOCSFEATURE_64:
                name, = backups.list_backups(initial)
                self.assertEqual(backups.load_backup(initial, name), initial.values)
            return self.feature_report(fd, request, data, mutate)

        with patch.object(settings, "ioctl", side_effect=verify_backup_before_write):
            snapshot = settings.apply_settings(initial, {"ff_strength": -35, "mechanical_damper": 42})
        self.assertEqual(snapshot.values, initial.values | {"ff_strength": -35, "mechanical_damper": 42})
        packet = bytes.fromhex("80018403ddff0319002a000a64646464") + bytes(48)
        self.assertEqual(self.writes, [packet])
        self.assertEqual(self.open.call_args.args[1] & os.O_ACCMODE, os.O_RDWR)

    def test_backup_failure_prevents_device_writes(self):
        initial = settings.read_settings()
        with (patch.object(backups, "save_backup", side_effect=OSError("disk full")),
              self.assertRaisesRegex(OSError, "Backup failed.*disk full")):
            settings.apply_settings(initial, {"mechanical_damper": 42})
        self.assertEqual(self.writes, [])

    def test_settings_change_while_backup_is_saving_prevents_device_writes(self):
        initial = settings.read_settings()
        save = backups.save_backup

        def save_then_change_setting(snapshot):
            name = save(snapshot)
            self.status[6] = 4
            return name

        with (patch.object(backups, "save_backup", side_effect=save_then_change_setting),
              self.assertRaisesRegex(ValueError, "changed while saving the backup")):
            settings.apply_settings(initial, {"mechanical_damper": 42})
        self.assertEqual(self.writes, [])

    def test_nondefault_smoothness_allows_writes_and_is_preserved(self):
        self.status[6] = 2
        initial = settings.read_settings()
        self.assertTrue(initial.writable)
        self.assertEqual(initial.values["smoothness"], 2)

        snapshot = settings.apply_settings(initial, {"mechanical_damper": 42})
        self.assertEqual(snapshot.values, initial.values | {"mechanical_damper": 42})
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.writes[0][6], 2)
        self.assertEqual(self.status[6], 2)

    def test_all_groups_preserve_live_unrelated_bytes_and_match_the_wire_format(self):
        initial = settings.read_settings()
        self.status[21] = 0x88
        self.status[51] = 0x99
        changes = {
            "wheel_rotation_speed": 43, "mechanical_centering": 26, "center_damper": 28,
            "mechanical_friction": 33, "game_centering": 110, "game_inertia": 70,
            "game_damper": 200, "game_friction": 21, "feedback_detail": 10,
            "angle_lock_strength": 2, "mechanical_inertia": 5, "filter_level": 20,
        }
        snapshot = settings.apply_settings(initial, changes)
        self.assertEqual(snapshot.values, initial.values | changes)
        self.assertEqual(self.writes, [
            bytes.fromhex("8001 8403 6400 032b1a201c21 6e46c815") + bytes(48),
            bytes.fromhex("8002 8403 0a0902880564") + bytes(54),
            bytes.fromhex("8004 00ff d4e51499 000000 3c 0000 1347") + bytes(48),
        ])
        self.assertEqual(self.status[47], 0xFF)
        self.assertEqual(self.status[51], 0x99)
        self.assertEqual(self.status[55], 60)

    def test_captured_alpha_fields_can_be_changed_and_restored(self):
        baseline = bytes(self.status)
        initial = settings.read_settings()
        changes = {"max_torque": 95, "smoothness": 2, "feedback_frequency": 8}

        changed = settings.apply_settings(initial, changes)
        self.assertEqual(changed.values, initial.values | changes)
        self.assertEqual(self.writes, [
            bytes.fromhex("8001 8403 6400 02190020000a 64646464") + bytes(48),
            bytes.fromhex("8002 8403 090801b2005f") + bytes(54),
        ])
        name, = backups.list_backups(changed)
        self.assertEqual(settings.apply_settings(changed, backups.load_backup(changed, name)), initial)
        redo, original = backups.list_backups(initial)
        self.assertEqual(backups.load_backup(initial, redo), changed.values)
        self.assertEqual(backups.load_backup(initial, original), initial.values)
        self.assertEqual(self.status, baseline)

    def test_backup_scope_checks_usb_revision_firmware_and_report_layout(self):
        initial = settings.read_settings()
        name = backups.save_backup(initial)
        for different in (
            replace(initial, _firmware_number=18196),
            replace(initial, identity=replace(initial.identity, usb_revision="0200")),
            replace(initial, identity=replace(initial.identity, descriptor_sha256="a" * 64)),
        ):
            with self.subTest(different=different):
                self.assertEqual(backups.list_backups(different), [])
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    backups.load_backup(different, name)

    def test_vendor_ranges_gate_new_fields(self):
        snapshot = settings.read_settings()
        for name, maximum in (("max_torque", 100), ("smoothness", 10), ("feedback_frequency", 9)):
            for value in (-1, maximum + 1, True):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(ValueError, "integer from 0"):
                    settings.apply_settings(snapshot, {name: value})
        self.assertEqual(self.writes, [])
        result = settings.apply_settings(snapshot, {"max_torque": 0, "smoothness": 10, "feedback_frequency": 0})
        self.assertEqual((result.values["max_torque"], result.values["smoothness"],
                          result.values["feedback_frequency"]), (0, 10, 0))

    def test_bridge_reservation_blocks_both_read_and_apply(self):
        snapshot = settings.read_settings()
        self.open.reset_mock()
        with reserve_bridge():
            with self.assertRaisesRegex(OSError, "already owns"):
                settings.read_settings()
            with self.assertRaisesRegex(OSError, "already owns"):
                settings.apply_settings(snapshot, {"mechanical_damper": 30})
        self.open.assert_not_called()

    def test_short_wrong_or_unsupported_reports_never_write(self):
        snapshot = settings.read_settings()
        self.get_count = 63
        with self.assertRaisesRegex(OSError, "Unexpected"):
            settings.apply_settings(snapshot, {"ff_strength": 80})
        self.get_count = 64
        self.status[1] = 0
        with self.assertRaisesRegex(OSError, "Unexpected"):
            settings.read_settings()
        self.status[1] = 6
        self.status[12] = 201
        with self.assertRaisesRegex(ValueError, "unsupported values"):
            settings.apply_settings(snapshot, {"ff_strength": 80})
        self.assertEqual(self.writes, [])

    def test_unverified_firmware_with_valid_matching_layout_can_apply_and_save_backup(self):
        pack_into("<H", self.status, 58, 18196)
        initial = settings.read_settings()
        self.assertEqual(initial.firmware, "v196")
        self.assertTrue(initial.writable)
        self.assertFalse(initial.verified_firmware)
        self.assertFalse(settings._supports_writes(PROFILE, 18196))
        changed = settings.apply_settings(initial, {"smoothness": 4})
        self.assertEqual(changed.values["smoothness"], 4)
        name, = backups.list_backups(initial)
        self.assertEqual(backups.load_backup(initial, name), initial.values)

    def test_other_firmware_with_invalid_full_report_has_basic_readback_only(self):
        pack_into("<H", self.status, 58, 18196)
        self.status[50] = 255
        snapshot = settings.read_settings()
        self.assertEqual(snapshot.values, {"max_angle": 900, "ff_strength": 100, "mechanical_damper": 32})
        self.assertIsNone(snapshot.wheel_channel)
        self.assertFalse(snapshot.writable)
        self.assertEqual(settings.apply_settings(snapshot, {"max_angle": 900}), snapshot)
        for name in ("filter_level", "max_torque", "smoothness", "feedback_frequency"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "readback only"):
                settings.apply_settings(snapshot, {name: 5})
        self.assertEqual(self.writes, [])

    def test_other_usb_revision_has_legacy_readback_only(self):
        self.profile.return_value = replace(PROFILE, usb_revision="0211")
        snapshot = settings.read_settings()
        self.assertFalse(snapshot.writable)
        with self.assertRaisesRegex(ValueError, "readback only"):
            settings.apply_settings(snapshot, {"mechanical_damper": 42})
        self.assertEqual(self.writes, [])

    def test_other_output_layout_remains_unsupported(self):
        self.profile.return_value = replace(PROFILE, output_matches=False)
        with self.assertRaisesRegex(ValueError, "require a recognized SIMAGIC Alpha-series base"):
            settings.read_settings()
        self.profile.return_value = replace(PROFILE, raw_path=None)
        with self.assertRaisesRegex(ValueError, "require a recognized"):
            settings.read_settings()
        self.open.assert_not_called()

    def test_firmware_band_must_agree_with_the_usb_model_name(self):
        self.profile.return_value = replace(PROFILE, model="Alpha Mini")
        with self.assertRaisesRegex(ValueError, "different model"):
            settings.read_settings()
        self.assertEqual(self.writes, [])

    def test_invalid_values_and_unchanged_settings_never_write(self):
        snapshot = settings.read_settings()
        for changes in ({"unknown": 1}, {"wheel_channel": 42}, {"ff_strength": True}, {"ff_strength": 101},
                        {"mechanical_damper": -1}, {"max_angle": 89}, {"game_inertia": 201},
                        {"angle_lock_strength": 3}, {"filter_level": 21}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                settings.apply_settings(snapshot, changes)
        self.assertEqual(settings.apply_settings(snapshot, {"max_angle": 900}), snapshot)
        self.assertEqual(self.writes, [])

    def test_changed_identity_or_editable_fields_reject_stale_snapshot(self):
        snapshot = settings.read_settings()
        self.profile.return_value = replace(PROFILE, usb_inode=121)
        with self.assertRaisesRegex(ValueError, "wheelbase changed"):
            settings.apply_settings(snapshot, {"ff_strength": 80})
        self.profile.return_value = PROFILE
        self.same_node.return_value = False
        with self.assertRaisesRegex(ValueError, "wheelbase changed"):
            settings.apply_settings(snapshot, {"ff_strength": 80})
        self.same_node.return_value = True
        for offset in (6, 9, 14, 18, 19, 23, 50):
            with self.subTest(offset=offset):
                previous = self.status[offset]
                self.status[offset] = previous - 1 if previous else 1
                with self.assertRaisesRegex(ValueError, "settings changed"):
                    settings.apply_settings(snapshot, {"ff_strength": 80})
                self.status[offset] = previous
        self.assertEqual(self.writes, [])

    def test_rotation_respects_existing_lock_and_requires_center(self):
        snapshot = settings.read_settings()
        with self.assertRaisesRegex(ValueError, "at least the steering lock"):
            settings.apply_settings(snapshot, {"max_angle": 540})
        self.axis.return_value = (16000, 0, 65535, 0, 4095, 0)
        with self.assertRaisesRegex(ValueError, "Center the steering wheel"):
            settings.apply_settings(snapshot, {"max_angle": 1080})
        with self.assertRaisesRegex(ValueError, "Center the steering wheel"):
            settings.apply_settings(snapshot, {"ff_strength": 85, "angle_lock": 540})
        self.assertEqual(self.writes, [])
        self.axis.return_value = (32017, 0, 65535, 0, 4095, 0)
        result = settings.apply_settings(snapshot, {"max_angle": 1080})
        self.assertEqual(result.values["max_angle"], 1080)
        self.assertEqual(self.status[16:18], bytes.fromhex("8403"))

    def test_lower_lock_before_max_and_raise_max_before_lock(self):
        snapshot = settings.read_settings()
        result = settings.apply_settings(snapshot, {"max_angle": 540, "angle_lock": 360})
        self.assertEqual((result.values["max_angle"], result.values["angle_lock"]), (540, 360))
        self.assertEqual([packet[:2] for packet in self.writes], [b"\x80\x02", b"\x80\x01"])
        self.writes.clear()
        result = settings.apply_settings(result, {"max_angle": 1080, "angle_lock": 900})
        self.assertEqual((result.values["max_angle"], result.values["angle_lock"]), (1080, 900))
        self.assertEqual([packet[:2] for packet in self.writes], [b"\x80\x01", b"\x80\x02"])

    def test_partial_failure_reports_confirmed_changes_and_halts_later_groups(self):
        snapshot = settings.read_settings()
        self.incomplete_write = 2
        with self.assertRaisesRegex(OSError, "Some changes were confirmed.*Before-change backup"):
            settings.apply_settings(snapshot, {"ff_strength": 85, "feedback_detail": 7, "filter_level": 4})
        self.assertEqual([packet[:2] for packet in self.writes], [b"\x80\x01", b"\x80\x02"])
        partially_applied = settings.read_settings()
        self.assertEqual(partially_applied.values, snapshot.values | {"ff_strength": 85})
        name, = backups.list_backups(partially_applied)
        self.assertEqual(backups.load_backup(partially_applied, name), snapshot.values)

    def test_unconfirmed_write_never_sends_a_second_report(self):
        snapshot = settings.read_settings()
        self.emulate_write = False
        with self.assertRaisesRegex(OSError, "Refresh to read the current settings"):
            settings.apply_settings(snapshot, {"ff_strength": 80, "feedback_detail": 14, "filter_level": 7})
        self.assertEqual(len(self.writes), 1)
        self.emulate_write = True
        self.change_other_setting = True
        with self.assertRaisesRegex(OSError, "preservation of related settings"):
            settings.apply_settings(snapshot, {"ff_strength": 80, "feedback_detail": 14, "filter_level": 7})
        self.assertEqual(len(self.writes), 2)


# Live status captured from an Alpha Ultimate v195 (settings data only).
CAPTURED_STATUS = bytes.fromhex(
    "8106840364000319002000 0a64646464 8403090901000064 5a005a005a000000"
    "64000000640000006400000064 0000ff 00000000000000 3c23001347 25329648"
)
FILTER_SET_FRAME = bytes.fromhex("8004 00ff 0000 0100 0000 003c 2300 1347") + bytes(48)
FILTER_RESTORE_FRAME = bytes.fromhex("8004 00ff 0000 0000 0000 003c 2300 1347") + bytes(48)


class FilterLevelFrameTest(SimulatedSettingsDevice):
    def setUp(self):
        super().setUp()
        self.assertEqual(len(CAPTURED_STATUS), 64)
        self.status = bytearray(CAPTURED_STATUS)

    def test_captured_status_change_and_restore_send_the_confirmed_frames(self):
        initial = settings.read_settings()
        self.assertEqual(initial.values["filter_level"], 0)
        changed = settings.apply_settings(initial, {"filter_level": 1})
        self.assertEqual(changed.values, initial.values | {"filter_level": 1})
        self.assertEqual(self.writes, [FILTER_SET_FRAME])
        self.assertEqual(self.status, CAPTURED_STATUS[:50] + b"\x01" + CAPTURED_STATUS[51:])

        restored = settings.apply_settings(changed, {"filter_level": 0})
        self.assertEqual(restored, initial)
        self.assertEqual(self.writes, [FILTER_SET_FRAME, FILTER_RESTORE_FRAME])
        self.assertEqual(bytes(self.status), CAPTURED_STATUS)

    def test_alpha_never_gets_the_80_10_frame(self):
        initial = settings.read_settings()
        settings.apply_settings(initial, {"filter_level": 20, "mechanical_damper": 40, "feedback_detail": 50})
        self.assertEqual([packet[:2] for packet in self.writes], [b"\x80\x01", b"\x80\x02", b"\x80\x04"])
        self.assertFalse(any(packet[1] == 0x10 for packet in self.writes))
        self.assertNotIn(b"\x80\x10", [header[:2] for header, _ in settings._GROUPS.values()])

    def test_frame_byte_2_is_zero_and_byte_13_keeps_only_the_low_nibble(self):
        self.status[46] = 0x5A
        self.status[57] = 0xB6
        initial = settings.read_settings()
        settings.apply_settings(initial, {"filter_level": 3})
        frame, = self.writes
        self.assertEqual(frame[:2], b"\x80\x04")
        self.assertEqual(frame[2], 0)
        self.assertEqual(frame[13], 0x06)
        self.assertEqual(frame[6], 3)
        self.assertEqual(frame[3:13], bytes(self.status[47:57]))
        self.assertEqual(frame[14:16], CAPTURED_STATUS[58:60])
        self.assertEqual(frame[16:], bytes(48))
        # Readback checks those bytes and the device kept them as read.
        self.assertEqual((self.status[46], self.status[57], self.status[55]), (0x5A, 0xB6, 0x3C))

    def test_readback_rejects_a_changed_wireless_channel_or_shifter_byte(self):
        for offset in (46, 55, 56, 57):
            with self.subTest(offset=offset):
                self.status = bytearray(CAPTURED_STATUS)
                self.writes.clear()
                initial = settings.read_settings()
                emulate = self.feature_report

                def drift(fd, request, data, mutate=None, offset=offset):
                    result = emulate(fd, request, data, mutate)
                    if request == settings._HIDIOCSFEATURE_64:
                        self.status[offset] ^= 0x01
                    return result

                with (patch.object(settings, "ioctl", side_effect=drift),
                      self.assertRaisesRegex(OSError, "preservation of related settings")):
                    settings.apply_settings(initial, {"filter_level": 2})
                self.assertEqual(len(self.writes), 1)

    def test_other_groups_are_unchanged_by_the_filter_frame(self):
        initial = settings.read_settings()
        settings.apply_settings(initial, {"mechanical_damper": 33, "feedback_detail": 8})
        self.assertEqual(self.writes, [
            b"\x80\x01" + CAPTURED_STATUS[2:9] + b"\x21" + CAPTURED_STATUS[10:16] + bytes(48),
            b"\x80\x02" + CAPTURED_STATUS[16:18] + b"\x08" + CAPTURED_STATUS[19:24] + bytes(54),
        ])

    def test_auto_restore_resends_the_original_filter_frame(self):
        original = bytearray(CAPTURED_STATUS)
        self.status[50] = 4
        self.assertIn("restored automatically", settings._auto_restore(RAW_FD, PROFILE, original, [4]))
        self.assertEqual(self.writes, [FILTER_RESTORE_FRAME])
        self.assertEqual(bytes(self.status), CAPTURED_STATUS)


if __name__ == "__main__":
    unittest.main()
