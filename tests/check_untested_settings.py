"""Exercise settings gating for physically untested wheelbases with a simulated hidraw device."""

from dataclasses import replace
import os
from struct import pack_into
import unittest
from unittest.mock import patch

from alpha_profile import HID_USB_ALPHA
from check_wheelbase_settings import PROFILE, SimulatedSettingsDevice
from device_registry import CRITICAL_FIELDS, UNTESTED_SAFE_FIELDS
import settings_gate as gate
import wheelbase_backups as backups
import wheelbase_settings as settings


MINI = replace(PROFILE, model="Alpha Mini", usb_serial="MINI0001")
ALPHA = replace(PROFILE, model="Alpha", usb_serial="ALPHA001")
ULTIMATE_OTHER = replace(PROFILE, descriptor_sha256="0" * 64, usb_serial="ULT00001")
FEEL_CHANGE = {"game_damper": 80, "feedback_detail": 12}


class UntestedSettingsTest(SimulatedSettingsDevice):
    """Reuse the simulated feature-report device from the verified settings checks."""

    def setUp(self):
        super().setUp()
        self.use(MINI, 17195)

    def use(self, profile, firmware):
        self.profile.return_value = profile
        pack_into("<H", self.status, 58, firmware)
        devinfo = patch.object(settings._input, "ioctl_devinfo", return_value=(
            *HID_USB_ALPHA, 0, f"SIMAGIC {profile.model}", "", ""))
        devinfo.start()
        self.addCleanup(devinfo.stop)

    def policy(self, name):
        patcher = patch.object(gate, "UNTESTED_WRITE_POLICY", name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ack(self, kind=gate.ACK_UNTESTED, profile=MINI):
        gate.acknowledge(profile.family_key, profile.usb_serial, kind)

    def test_user_choice_is_option_a(self):
        self.assertEqual(gate.UNTESTED_WRITE_POLICY, gate.POLICY_FEEL_TWO_STEP)
        self.assertEqual(gate.active_policy(), gate.POLICY_FEEL_TWO_STEP)
        self.assertIn("wheel_channel", CRITICAL_FIELDS)

    def test_before_the_warning_untested_models_are_read_only_with_known_fields(self):
        for profile, firmware in ((MINI, 17195), (ALPHA, 16195), (ULTIMATE_OTHER, 18195)):
            with self.subTest(model=profile.model, descriptor=profile.descriptor_sha256[:4]):
                self.use(profile, firmware)
                snapshot = settings.read_settings()
                self.assertEqual(set(snapshot.values), set(UNTESTED_SAFE_FIELDS))
                for hidden in ("smoothness", "feedback_frequency", "max_torque", "filter_level"):
                    self.assertNotIn(hidden, snapshot.values)
                self.assertFalse(snapshot.writable)
                self.assertFalse(snapshot.tested)
                self.assertEqual(snapshot.writable_fields, frozenset())
                self.assertEqual(snapshot.access.next_ack, gate.ACK_UNTESTED)
                self.assertEqual(snapshot.wheel_channel, 60)
                with self.assertRaisesRegex(ValueError, "Blocked"):
                    settings.apply_settings(snapshot, FEEL_CHANGE)
        self.assertEqual(self.writes, [])
        self.assertTrue(all(call.args[1] & os.O_ACCMODE == os.O_RDONLY for call in self.open.call_args_list))

    def test_disabled_policy_still_available_as_a_kill_switch(self):
        self.policy(gate.POLICY_DISABLED)
        snapshot = settings.read_settings()
        self.assertFalse(snapshot.writable)
        self.assertIsNone(snapshot.access.next_ack)
        with self.assertRaisesRegex(ValueError, "disabled"):
            settings.apply_settings(snapshot, FEEL_CHANGE)
        with self.assertRaisesRegex(ValueError, "disabled"):
            self.ack()
        self.assertEqual(self.writes, [])

    def test_option_a_feel_after_warning_critical_confirmed_on_every_change(self):
        self.ack()
        snapshot = settings.read_settings()
        self.assertEqual(snapshot.writable_fields, UNTESTED_SAFE_FIELDS)
        self.assertEqual(snapshot.access.confirm_each, UNTESTED_SAFE_FIELDS & CRITICAL_FIELDS)
        self.assertIsNone(snapshot.access.next_ack)
        changed = settings.apply_settings(snapshot, FEEL_CHANGE)
        self.assertEqual({k: changed.values[k] for k in FEEL_CHANGE}, FEEL_CHANGE)
        name, = backups.list_backups(snapshot)
        self.assertEqual(backups.load_backup(snapshot, name), snapshot.values)
        writes = len(self.writes)
        for critical in ({"ff_strength": -50}, {"max_angle": 1080}, {"angle_lock": 540},
                         {"angle_lock_strength": 2}, {"game_damper": 90, "max_angle": 1080}):
            with self.subTest(critical=critical):
                with self.assertRaisesRegex(gate.CriticalConfirmationRequired, "second confirmation"):
                    settings.apply_settings(changed, critical)
        self.assertEqual(len(self.writes), writes)
        changed = settings.apply_settings(changed, {"max_angle": 1080}, confirm_critical=True)
        self.assertEqual(changed.values["max_angle"], 1080)
        # The confirmation is not remembered: the next critical change asks again.
        with self.assertRaises(gate.CriticalConfirmationRequired):
            settings.apply_settings(changed, {"max_angle": 900})
        reversed_force = settings.apply_settings(changed, {"ff_strength": -50}, confirm_critical=True)
        self.assertEqual(reversed_force.values["ff_strength"], -50)
        with self.assertRaises(gate.CriticalConfirmationRequired):
            settings.apply_settings(reversed_force, {"ff_strength": 40})

    def test_positive_strength_changes_are_feel_changes(self):
        self.ack()
        snapshot = settings.read_settings()
        self.assertEqual(settings.apply_settings(snapshot, {"ff_strength": 80}).values["ff_strength"], 80)
        self.assertEqual(gate.critical_changes(snapshot.access, {"ff_strength": 0}, {"ff_strength": 100}), [])
        self.assertEqual(gate.critical_changes(snapshot.access, {"ff_strength": -1}, {"ff_strength": 100}),
                         ["ff_strength"])

    def test_critical_confirmation_cannot_be_saved(self):
        with self.assertRaisesRegex(ValueError, "confirmed each time"):
            self.ack(gate.CONFIRM_CRITICAL)
        with self.assertRaisesRegex(ValueError, "Unknown consent"):
            gate.set_consent("untested-critical-settings", {"family": "alpha_mini", "serial": "MINI0001"}, True)

    def test_option_b_one_warning_unlocks_all_known_fields(self):
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        self.ack()
        snapshot = settings.read_settings()
        self.assertEqual(snapshot.writable_fields, UNTESTED_SAFE_FIELDS)
        self.assertEqual(snapshot.access.confirm_each, frozenset())
        self.assertEqual(settings.apply_settings(snapshot, {"max_angle": 1080}).values["max_angle"], 1080)

    def test_option_c_feel_only_never_unlocks_critical_fields(self):
        self.policy(gate.POLICY_FEEL_ONLY)
        self.ack()
        snapshot = settings.read_settings()
        self.assertEqual(snapshot.writable_fields, UNTESTED_SAFE_FIELDS - CRITICAL_FIELDS)
        with self.assertRaisesRegex(ValueError, "Blocked"):
            settings.apply_settings(snapshot, {"max_angle": 1080}, confirm_critical=True)
        self.assertEqual(self.writes, [])

    def test_restore_of_a_critical_field_also_needs_the_confirmation(self):
        self.ack()
        snapshot = settings.read_settings()
        changed = settings.apply_settings(snapshot, {"max_angle": 1080}, confirm_critical=True)
        with self.assertRaises(gate.CriticalConfirmationRequired):
            settings.restore_backup(changed)
        self.assertEqual(settings.restore_backup(changed, confirm_critical=True).values, snapshot.values)

    def test_acknowledgement_is_per_serial_and_family(self):
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        self.ack()
        self.use(replace(MINI, usb_serial="MINI0002"), 17195)
        self.assertFalse(settings.read_settings().writable)
        self.use(replace(MINI, usb_serial=None), 17195)
        snapshot = settings.read_settings()
        self.assertFalse(snapshot.writable)
        self.assertIn("serial", snapshot.access.reason)
        self.use(MINI, 17195)
        self.assertTrue(settings.read_settings().writable)
        gate.acknowledge(MINI.family_key, MINI.usb_serial, gate.ACK_UNTESTED, False)
        self.assertFalse(settings.read_settings().writable)

    def test_environment_kill_switch_disables_writes(self):
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        self.ack()
        snapshot = settings.read_settings()
        with patch.dict(os.environ, {"HIDRELAY_UNTESTED_SETTINGS": "disabled"}):
            with self.assertRaisesRegex(ValueError, "disabled"):
                settings.apply_settings(snapshot, FEEL_CHANGE)
        self.assertEqual(self.writes, [])

    def test_out_of_range_requests_are_clamped(self):
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        self.ack()
        snapshot = settings.read_settings()
        result = settings.apply_settings(snapshot, {"game_damper": 250, "mechanical_friction": -5})
        self.assertEqual((result.values["game_damper"], result.values["mechanical_friction"]), (200, 0))
        with self.assertRaisesRegex(ValueError, "integer"):
            settings.apply_settings(result, {"game_damper": True})

    def test_failed_readback_restores_sent_groups_automatically(self):
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        self.ack()
        snapshot = settings.read_settings()
        before = bytes(self.status)
        self.incomplete_write = 2
        with self.assertRaisesRegex(OSError, "restored automatically.*Before-change backup"):
            settings.apply_settings(snapshot, {"ff_strength": 85, "feedback_detail": 7})
        self.assertEqual([packet[:2] for packet in self.writes], [b"\x80\x01", b"\x80\x02", b"\x80\x01"])
        self.assertEqual(bytes(self.status[:24]), before[:24])
        self.assertEqual(settings.read_settings().values, snapshot.values)

    def test_unconfirmed_write_needs_no_restore_when_nothing_changed(self):
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        self.ack()
        snapshot = settings.read_settings()
        self.emulate_write = False
        with self.assertRaisesRegex(OSError, "restored automatically"):
            settings.apply_settings(snapshot, {"game_damper": 80})
        self.assertEqual(len(self.writes), 1)

    def test_restore_failure_points_to_backup(self):
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        self.ack()
        snapshot = settings.read_settings()
        self.change_other_setting = True
        with self.assertRaisesRegex(OSError, "Automatic restore failed.*Restore from backup"):
            settings.apply_settings(snapshot, {"game_damper": 80})

    def test_one_click_restore_applies_newest_backup(self):
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        self.ack()
        snapshot = settings.read_settings()
        with self.assertRaisesRegex(ValueError, "No saved backups"):
            settings.restore_backup(snapshot)
        changed = settings.apply_settings(snapshot, FEEL_CHANGE)
        restored = settings.restore_backup(changed)
        self.assertEqual(restored.values, snapshot.values)

    def test_evo_and_unknown_families_are_always_read_only(self):
        for policy in gate.POLICIES:  # EVO and unknown stay read-only in every option
            for family in ("evo_sport", "evo", "evo_pro", "evo_ultra", None, "not-a-family"):
                with self.subTest(policy=policy, family=family):
                    access = gate.settings_access(family, "SERIAL01", policy=policy)
                    self.assertEqual((access.visible, access.writable, access.pending), (frozenset(), frozenset(), ()))
        self.policy(gate.POLICY_ALL_ONE_WARNING)
        for family in ("evo_pro", None):
            with self.assertRaisesRegex(ValueError, "no untested-settings warning"):
                gate.acknowledge(family, "SERIAL01", gate.ACK_UNTESTED)

    def test_verified_ultimate_keeps_tested_full_field_set(self):
        access = gate.settings_access("alpha_ultimate", None, verified=True, policy=gate.POLICY_DISABLED)
        self.assertTrue(access.tested)
        self.assertIn("filter_level", access.writable)
        self.assertIn("max_torque", access.writable)

    def test_warning_text_names_model_and_serial_suffix(self):
        text = gate.warning_text(gate.ACK_UNTESTED, "Alpha Mini", "MINI0001")
        self.assertIn("Alpha Mini", text)
        self.assertIn("0001", text)
        self.assertIn("not been physically tested", text)


if __name__ == "__main__":
    unittest.main()
