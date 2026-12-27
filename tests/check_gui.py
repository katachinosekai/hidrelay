"""Check the GUI without a wheel using QT_QPA_PLATFORM=offscreen."""

import json
from pathlib import Path
import shlex
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QTabWidget

from hidrelay_gui import BridgeWindow, IDENTIFICATION_ERROR, bridge_log_status, main, probe_arguments, steam_command
from setup_requirements import WheelConnection


PROTON_ASSIGNMENTS = (
    "PROTON_LOG=1", "PROTON_USE_WINED3D=1", "PROTON_NO_FSYNC=1",
    "PROTON_NO_NTSYNC=1", "PROTON_USE_XALIA=0",
)


class BridgeWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = patch.dict("os.environ", {"XDG_CONFIG_HOME": directory.name})
        config.start()
        self.addCleanup(config.stop)
        self.probe = Path(directory.name) / "fake probe.py"
        self.report = {
            "model": "Alpha Mini", "usb_id": "0483:0522", "usb_revision": "0210",
            "descriptor_sha256": "a" * 64, "verified": False, "output_matches": True,
            "trial_allowed": True, "family": "alpha_mini", "ffb_tier": "experimental",
            "ffb_reason": "Untested descriptor.",
        }
        self.write_probe(self.report)
        self.runner = Path(directory.name) / "runner's path"
        self.window = BridgeWindow(self.probe, self.runner)
        self.window.show()
        self.addCleanup(self.close_window)

    def write_probe(self, report, *, exit_code=0):
        self.probe.write_text(
            "import sys\n"
            "if sys.argv[1:] == ['--compatibility-report']:\n"
            "    print('/dev/input/by-id/example-private-serial', file=sys.stderr)\n"
            f"    print({json.dumps(report)!r})\n"
            f"    sys.exit({exit_code})\n"
            "print(' '.join(sys.argv[1:]), flush=True)\n"
            "print('2026-12-09 12:00:00,000 READY name=Test Wheel', file=sys.stderr)\n"
            "assert sys.stdin.read() == ''\n"
            "print('STOP', end='')\n",
            encoding="utf-8",
        )

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(predicate(), self.window.log.toPlainText())

    def check_wheel(self):
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())

    def close_window(self):
        self.window.close()
        self.wait_for(lambda: all(process.state() == QProcess.ProcessState.NotRunning
                                  for process in (self.window.bridge, self.window.wheel_check)))
        self.window.deleteLater()
        self.app.processEvents()

    def test_default_command_and_options_are_copyable(self):
        default_command = [str(self.runner), "--", "%command%"]
        self.assertEqual(shlex.split(self.window.command.text()), default_command)
        self.window.wheel.setCurrentIndex(1)
        self.window.force.setCurrentIndex(1)
        self.window.mangohud.click()
        self.window.gamemode.click()
        self.window.obs.click()
        for assignment in PROTON_ASSIGNMENTS:
            option = self.window.proton_options[assignment]
            self.assertFalse(option.isChecked())
            option.click()
        self.window.copy_button.click()
        command_tail = [str(self.runner), "--hide-physical", "--trial", "--",
                        "gamemoderun", "obs-gamecapture", "%command%"]
        expected = ["MANGOHUD=1", *PROTON_ASSIGNMENTS, *command_tail]
        copied = self.app.clipboard().text()
        self.assertEqual(shlex.split(copied), expected)
        self.assertEqual(copied.count("%command%"), 1)
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

        for index, assignment in enumerate(PROTON_ASSIGNMENTS):
            self.window.proton_options[assignment].click()
            expected = ["MANGOHUD=1", *PROTON_ASSIGNMENTS[index + 1:], *command_tail]
            self.assertEqual(shlex.split(self.window.command.text()), expected)
        self.assertEqual(self.window.copy_button.text(), "&Copy")

        self.window.proton_options["PROTON_LOG=1"].click()
        self.close_window()
        self.window = BridgeWindow(self.probe, self.runner)
        self.window.show()
        self.assertEqual(shlex.split(self.window.command.text()), default_command)

    def test_path_containing_steam_token_is_not_substituted(self):
        runner = Path("/path with %command%/run")
        command = steam_command(runner, "--virtual-identity", "--balanced",
                                mangohud=False, gamemode=False, obs=False,
                                proton_options=("PROTON_LOG=1",))
        self.assertEqual(command.count("%command%"), 1)
        self.assertEqual(shlex.split(command),
                         ["PROTON_LOG=1", str(runner), "--virtual-identity", "--balanced", "--", "%command%"])

    def test_custom_telemetry_source_builds_command(self):
        game = self.window.gts_rpm_game
        index = game.findData("custom")
        self.assertGreater(index, 1)
        self.assertIn("20800", game.itemText(index))
        self.assertIn("Automatic never picks it", self.window.rpm_help.accessibleDescription())
        game.setCurrentIndex(index)
        self.window.gts_max_rpm.setValue(8000)
        words = shlex.split(self.window.command.text())
        self.assertEqual(words[words.index("--gts-rpm"):words.index("--")],
                         ["--gts-rpm", "custom", "--gts-max-rpm", "8000"])

    def test_drs_light_choice_is_carried_into_f1_and_automatic_commands(self):
        game, drs = self.window.gts_rpm_game, self.window.gts_drs
        self.assertEqual([drs.itemData(i) for i in range(drs.count())], ["open", "allowed"])
        self.assertEqual(drs.currentData(), "open")
        self.assertTrue(drs.isEnabled())
        self.assertIn("F1 only", self.window.drs_help.accessibleDescription())
        self.assertIs(self.window.drs_label.buddy(), drs)
        self.assertNotIn("--gts-drs", self.window.command.text())
        drs.setCurrentIndex(drs.findData("allowed"))
        words = shlex.split(self.window.command.text())
        self.assertEqual(words[words.index("--gts-drs"):words.index("--")], ["--gts-drs", "allowed"])
        game.setCurrentIndex(game.findData("f1"))
        words = shlex.split(self.window.command.text())
        self.assertEqual(words[words.index("--gts-rpm"):words.index("--")],
                         ["--gts-rpm", "f1", "--gts-drs", "allowed"])
        for source in ("ac", "custom", "off"):
            game.setCurrentIndex(game.findData(source))
            self.assertFalse(drs.isEnabled())
            self.assertNotIn("--gts-drs", self.window.command.text())
        self.assertEqual(steam_command(self.runner, "--native-identity", None, mangohud=False, gamemode=False,
                                       obs=False, gts_rpm="f1", gts_drs="open").split()[-4:],
                         ["--gts-rpm", "f1", "--", "%command%"])

    def test_rpm_launch_options_default_to_automatic_with_optional_fallback_redline(self):
        game = self.window.gts_rpm_game
        redline = self.window.gts_max_rpm
        self.assertEqual(game.itemText(0), "Automatic (detect game)")
        self.assertEqual(game.currentIndex(), 0)
        self.assertEqual(game.itemText(1), "Off")
        self.assertTrue(redline.isEnabled())
        self.assertIn("Steam", self.window.rpm_help.accessibleDescription())
        rpm_label = next(label for label in self.window.findChildren(QLabel) if label.buddy() == game)
        self.assertIn("telemetry", self.window.rpm_help.accessibleDescription())
        self.assertIn("redline is unavailable", self.window.redline_help.accessibleDescription())
        self.assertFalse(game.toolTip())
        self.assertFalse(rpm_label.toolTip())
        self.assertFalse(redline.toolTip())
        self.assertFalse(self.window.redline_label.toolTip())
        self.window.gamemode.click()
        self.window.proton_options["PROTON_LOG=1"].click()
        prefix = ["PROTON_LOG=1", str(self.runner)]
        command = ["--", "gamemoderun", "%command%"]

        game.setCurrentIndex(game.findData("ac"))
        self.assertTrue(redline.isEnabled())
        self.assertEqual(shlex.split(self.window.command.text()), prefix + ["--gts-rpm", "ac"] + command)
        redline.setValue(7800)
        self.window.copy_button.click()
        self.assertEqual(shlex.split(self.app.clipboard().text()),
                         prefix + ["--gts-rpm", "ac", "--gts-max-rpm", "7800"] + command)

        redline.setValue(0)
        game.setCurrentIndex(0)
        self.assertTrue(redline.isEnabled())
        self.assertEqual(shlex.split(self.window.command.text()), prefix + command)
        redline.setValue(7800)
        self.assertEqual(shlex.split(self.window.command.text()),
                         prefix + ["--gts-max-rpm", "7800"] + command)

        game.setCurrentIndex(game.findData("off"))
        self.assertFalse(redline.isEnabled())
        self.assertEqual(shlex.split(self.window.command.text()), prefix + ["--no-gts-rpm"] + command)

    def test_one_lighting_tab_starts_monitor_and_reads_once_a_gts_is_seen(self):
        tabs = self.window.findChild(QTabWidget)
        names = [tabs.tabText(index) for index in range(tabs.count())]
        self.assertIn("Lighting", names)
        for old in ("Rim Diagram", "GTS Lighting", "Rim"):
            self.assertNotIn(old, names)
        rim, lighting = self.window.rim, self.window.gts_lighting
        self.assertIs(lighting, rim.lighting)
        report = bytearray(39)
        report[0], report[28] = 1, 5      # simulated GTS input report
        with patch("rim_diagram_widget.open_wheel_input", side_effect=ValueError("test wheel unavailable")) as opened, \
                patch("gts_lighting.read_lighting", side_effect=ValueError("test wheel unavailable")) as read:
            opened.assert_not_called()
            tabs.setCurrentWidget(rim)
            opened.assert_called_once_with()
            self.assertIn("test wheel unavailable", rim.rim_label.text())
            read.assert_not_called()                  # fail closed until the rim is known
            rim.feed_report(bytes(report))
            self.wait_for(lambda: read.called and not lighting.busy)
        read.assert_called_once_with()
        self.assertIn("test wheel unavailable", lighting.status.text())

    def test_start_stop_and_close_use_the_local_pipe(self):
        for option in self.window.proton_options.values():
            option.click()
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Ready")
        log = self.window.log.toPlainText().splitlines()
        self.assertEqual(log[-2], "--gui-session --live --grab --timeout 0 --dkms-force --native-identity")
        self.assertNotIn("--no-sine-effects", log[-2])
        self.assertNotIn("--no-teardown-commands", log[-2])
        self.assertFalse(self.window.wheel.isEnabled())
        self.window.stop_button.click()
        self.wait_for(lambda: self.window.status.text() == "Stopped")
        self.assertTrue(self.window.log.toPlainText().endswith("STOP"))
        self.assertTrue(self.window.wheel.isEnabled())

        self.window.wheel.setCurrentIndex(2)
        self.window.force.setCurrentIndex(2)
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Ready")
        log = self.window.log.toPlainText().splitlines()
        self.assertEqual(log[-2], "--gui-session --live --grab --timeout 0 --dkms-force")
        self.window.close()
        self.wait_for(lambda: not self.window.isVisible())
        self.assertEqual(self.window.status.text(), "Stopped")
        self.assertEqual(self.window.log.toPlainText().splitlines().count("STOP"), 2)

    def test_bridge_status_follows_wheel_disconnect_and_reconnect(self):
        self.probe.write_text(
            "import sys, time\n"
            "log = lambda text: (print('2026-12-26 12:00:00,000 ' + text, file=sys.stderr, flush=True), time.sleep(0.3))\n"
            "log('READY name=Test Wheel')\n"
            "log('WHEEL DISCONNECTED: The physical wheel disconnected. Motor output stopped')\n"
            "log('WHEEL REJECTED: Connected wheel has a different USB serial number. Staying detached')\n"
            "log('WHEEL RECONNECTED after 4.0 s: identity verified; motor output resumed.')\n"
            "assert sys.stdin.read() == ''\n",
            encoding="utf-8",
        )
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text().startswith("Wheel disconnected. Motor output stopped"))
        self.assertTrue(self.window.stop_button.isEnabled())
        self.wait_for(lambda: "different or unverified" in self.window.status.text())
        self.wait_for(lambda: self.window.status.text() == "Ready")
        self.assertIn("WHEEL RECONNECTED", self.window.log.toPlainText())
        self.window.stop_button.click()
        self.wait_for(lambda: self.window.status.text() == "Stopped")

    def test_bridge_log_status_ignores_unrelated_lines(self):
        self.assertIsNone(bridge_log_status("2026-12-26 12:00:00,000 Live motor output enabled."))
        self.assertIsNone(bridge_log_status("WHEEL DISCONNECTED without a timestamp prefix"))
        self.assertEqual(bridge_log_status("t READY name=x"), "Ready")

    def test_bridge_error_preserves_output_and_allows_retry(self):
        self.probe.write_text("raise SystemExit('wheel unavailable')\n", encoding="utf-8")
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Bridge failed")
        self.assertIn("wheel unavailable", self.window.log.toPlainText())
        self.assertTrue(self.window.start_button.isEnabled())
        self.assertFalse(self.window.stop_button.isEnabled())

    def test_wheel_check_has_no_bridge_start_and_copies_public_fields(self):
        self.write_probe(dict(self.report, serial="example-private-serial", devnode="/dev/hidraw0"))
        self.assertFalse(self.window.copy_report_button.isEnabled())
        self.window.check_button.click()
        self.assertFalse(self.window.start_button.isEnabled())
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Alpha Mini. Experimental: output layout validated, not physically tested.")
        self.window.copy_report_button.click()
        self.assertEqual(json.loads(self.app.clipboard().text()), self.report)
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)
        self.assertEqual(self.window.log.toPlainText(), "")

    def test_startup_checks_once_without_a_wheel_and_allows_retry(self):
        self.write_probe({"error": IDENTIFICATION_ERROR}, exit_code=1)
        with patch("wheelbase_settings.read_settings") as read, \
                patch("hidrelay_gui.QApplication") as app, \
                patch("hidrelay_gui.BridgeWindow", return_value=self.window), \
                patch.object(self.window, "check_wheel", wraps=self.window.check_wheel) as check:
            app.return_value.exec.side_effect = lambda: self.wait_for(
                lambda: self.window.wheel_status.text() == "Wheel could not be identified")
            main(["--probe", str(self.probe), "--runner", str(self.runner)])
            check.assert_called_once_with(load_settings=True)
            read.assert_not_called()

        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)
        self.assertTrue(self.window.check_button.isEnabled())
        self.write_probe(self.report)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.compatibility_report == self.report)
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

    def test_startup_reads_verified_wheel_settings_once(self):
        report = dict(self.report, model="Alpha Ultimate", verified=True, family="alpha_ultimate", ffb_tier="verified")
        self.write_probe(report)
        settings = SimpleNamespace(model=report["model"], firmware="v195", values={"max_angle": 900})
        page = self.window.wheelbase_settings
        with patch("wheelbase_settings.read_settings", return_value=settings) as read, \
                patch("wheelbase_settings.apply_settings") as apply, \
                patch("hidrelay_gui.QApplication") as app, \
                patch("hidrelay_gui.BridgeWindow", return_value=self.window):
            app.return_value.exec.side_effect = lambda: self.wait_for(lambda: page.firmware.text() == "v195")
            main(["--probe", str(self.probe), "--runner", str(self.runner)])
            self.assertEqual(page.inputs["max_angle"].value(), 900)
            self.check_wheel()
            read.assert_called_once_with()
            apply.assert_not_called()
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

    def allow_experimental(self):
        with patch("hidrelay_gui.QMessageBox.warning", return_value=QMessageBox.StandardButton.Yes):
            self.window.experimental_ffb.click()
        self.assertTrue(self.window.experimental_ffb.isChecked())

    def test_compatible_alpha_defaults_to_full_force_in_gui_and_steam(self):
        self.check_wheel()
        self.allow_experimental()
        self.assertIsNone(self.window.force.currentData())
        self.assertEqual(self.window.force.count(), 2)
        self.assertEqual(shlex.split(self.window.command.text()),
                         [str(self.runner), "--", "%command%"])
        self.window.start_button.click()
        self.wait_for(lambda: self.window.status.text() == "Ready")
        self.assertIn("--gui-session --live --grab --timeout 0 --dkms-force --native-identity",
                      self.window.log.toPlainText())
        self.window.stop_button.click()
        self.wait_for(lambda: self.window.status.text() == "Stopped")

    def test_default_force_choice_is_the_same_for_every_alpha_series_base(self):
        bases = (("Alpha Ultimate", "alpha_ultimate", "verified"), ("Alpha", "alpha", "experimental"),
                 ("Alpha Mini", "alpha_mini", "experimental"))
        for model, family, tier in bases:
            with self.subTest(model=model):
                self.write_probe(dict(self.report, model=model, family=family, ffb_tier=tier,
                                      verified=tier == "verified"))
                self.check_wheel()
                if tier == "experimental":
                    # Not accepted: the bridge stays blocked, as before.
                    self.assertTrue(self.window.experimental_ffb.isVisible())
                    self.assertFalse(self.window.start_button.isEnabled())
                    self.allow_experimental()
                self.assertTrue(self.window.start_button.isEnabled())
                self.assertEqual(self.window.force.currentIndex(), 0)
                self.assertIsNone(self.window.force.currentData())
                self.assertEqual([self.window.force.itemData(index) for index in range(self.window.force.count())],
                                 [None, "--trial"])
                self.assertEqual(shlex.split(self.window.command.text()), [str(self.runner), "--", "%command%"])
                self.assertEqual(probe_arguments(self.probe, "--native-identity", self.window.force.currentData()),
                                 [str(self.probe), "--gui-session", "--live", "--grab", "--timeout", "0",
                                  "--dkms-force", "--native-identity"])
                self.window.start_button.click()
                self.wait_for(lambda: self.window.status.text() == "Ready")
                log = self.window.log.toPlainText()
                self.assertIn("--dkms-force --native-identity", log)
                self.assertNotIn("--alpha-trial", log)
                self.window.stop_button.click()
                self.wait_for(lambda: self.window.status.text() == "Stopped")
                self.window.log.clear()

    def test_wheel_check_preserves_the_optional_gain_limit(self):
        self.window.force.setCurrentIndex(self.window.force.findData("--trial"))
        self.check_wheel()
        self.assertEqual(self.window.force.currentData(), "--trial")
        self.assertEqual(shlex.split(self.window.command.text()),
                         [str(self.runner), "--trial", "--", "%command%"])

    def test_force_mapping_information_tracks_the_selection(self):
        for mapping, description in ((None, "full-range"), ("--trial", "20%")):
            with self.subTest(mapping=mapping):
                self.window.force.setCurrentIndex(self.window.force.findData(mapping))
                info = self.window.force_help
                self.assertFalse(self.window.force.toolTip())
                self.assertIn(description, info.toolTip())
                self.assertIn("default", info.accessibleDescription())
                with patch("setting_help.QToolTip.showText") as show:
                    info.click()
                self.assertIn(description, show.call_args.args[1])
        self.assertEqual(self.window.force.findData("--balanced"), -1)

    def test_wheel_check_blocks_compatibility_on_output_layout_mismatch(self):
        self.write_probe(dict(self.report, output_matches=False, trial_allowed=False, ffb_tier="unavailable"), exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(),
                         "Alpha Mini. Output layout mismatch. Alpha compatibility unavailable.")
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

        self.write_probe(dict(self.report, model="Alpha Ultimate", verified=True, family="alpha_ultimate", ffb_tier="verified"))
        self.window.check_button.click()
        self.wait_for(lambda: self.window.start_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Alpha Ultimate. Verified compatibility.")
        self.assertEqual(self.window.bridge.state(), QProcess.ProcessState.NotRunning)

    def test_wheel_check_failure_can_be_copied_and_retried(self):
        self.write_probe({"error": "Access denied to /dev/input/by-id/example-private-serial"}, exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Wheel check failed")
        self.assertFalse(self.window.start_button.isEnabled())
        self.window.copy_report_button.click()
        self.assertEqual(json.loads(self.app.clipboard().text()), {"error": "Wheel check failed"})

        self.write_probe(self.report)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Alpha Mini. Experimental: output layout validated, not physically tested.")

    def test_wheel_identification_error_is_shareable(self):
        self.write_probe({"error": IDENTIFICATION_ERROR}, exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "Wheel could not be identified")
        self.window.copy_report_button.click()
        self.assertEqual(json.loads(self.app.clipboard().text()), {"error": IDENTIFICATION_ERROR})

    def test_automatic_refresh_coalesces_reconnect_and_preserves_wheelbase_edits(self):
        wheel = Path("/sys/devices/usb/wheel")
        initial = WheelConnection(((wheel, ("Alpha Mini", 10)),))
        reconnected = WheelConnection(((wheel, ("Alpha Mini", 11)),))
        settings = self.window.wheelbase_settings
        snapshot = SimpleNamespace(model="Alpha Mini", firmware="v195", values={"max_angle": 900})
        settings._show_snapshot(snapshot)
        settings.inputs["max_angle"].setValue(920)
        with (
            patch("hidrelay_gui.wheel_connection", return_value=initial) as observe,
            patch("hidrelay_gui.bridge_lock_held", return_value=False),
            patch.object(settings, "refresh") as refresh_settings,
        ):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            self.check_wheel()
            with patch.object(self.window, "check_wheel", wraps=self.window.check_wheel) as check:
                self.window.poll_wheel()
                self.window.poll_wheel()
                check.assert_not_called()

                observe.return_value = WheelConnection(())
                self.window.poll_wheel()
                observe.return_value = reconnected
                self.window.poll_wheel()
                check.assert_not_called()

                self.window.poll_wheel()
                self.wait_for(lambda: self.window.copy_report_button.isEnabled())
                self.window.poll_wheel()
                check.assert_called_once_with()
        refresh_settings.assert_not_called()
        self.assertIs(settings._snapshot, snapshot)
        self.assertEqual(settings.inputs["max_angle"].value(), 920)

    def test_automatic_refresh_defers_until_external_bridge_releases_wheel(self):
        connected = WheelConnection(((Path("/sys/devices/usb/wheel"), ("Alpha Mini", 10)),))
        with (
            patch("hidrelay_gui.wheel_connection", return_value=WheelConnection(())) as observe,
            patch("hidrelay_gui.bridge_lock_held", return_value=True) as held,
            patch.object(self.window, "check_wheel") as check,
        ):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            observe.return_value = connected
            self.window.poll_wheel()
            self.window.poll_wheel()
            check.assert_not_called()
            self.assertFalse(self.window.start_button.isEnabled())
            held.return_value = False
            self.window.poll_wheel()
            check.assert_called_once_with()

    def test_automatic_refresh_waits_for_input_device_nodes(self):
        devices = ((Path("/sys/devices/usb/wheel"), ("Alpha Mini", 10)),)
        with (
            patch("hidrelay_gui.wheel_connection", return_value=WheelConnection(())) as observe,
            patch("hidrelay_gui.bridge_lock_held", return_value=False),
            patch.object(self.window, "check_wheel") as check,
        ):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            observe.return_value = WheelConnection(devices, waiting_for_nodes=True)
            self.window.poll_wheel()
            self.window.poll_wheel()
            check.assert_not_called()
            observe.return_value = WheelConnection(devices)
            self.window.poll_wheel()
            self.window.poll_wheel()
            check.assert_called_once_with()

    def test_automatic_refresh_updates_permission_and_disconnect_status(self):
        devices = ((Path("/sys/devices/usb/wheel"), ("Alpha Mini", 10)),)
        with (
            patch("hidrelay_gui.wheel_connection", return_value=WheelConnection(devices)) as observe,
            patch("hidrelay_gui.bridge_lock_held", return_value=False),
        ):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            self.check_wheel()
            self.allow_experimental()
            for permissions in (("uinput",), ()):
                observe.return_value = WheelConnection(devices, permissions)
                self.window.poll_wheel()
                self.window.poll_wheel()
                self.wait_for(lambda: self.window.copy_report_button.isEnabled())
                self.assertEqual(self.window.start_button.isEnabled(), not permissions)
            observe.return_value = WheelConnection(())
            with patch("hidrelay_gui.scan_usb", return_value=[]):
                self.window.poll_wheel()
                self.window.poll_wheel()
        self.assertEqual(self.window.wheel_status.text(), "No supported SIMAGIC wheel connected.")
        self.assertFalse(self.window.start_button.isEnabled())

    def test_monitor_names_a_connected_evo_base_without_running_the_probe(self):
        evo = SimpleNamespace(kind="base", family_key="evo_ultra", ffb_reason="EVO-series bases differ.",
                              public=lambda: {"kind": "base", "name": "EVO Ultra", "ffb_reason": "EVO-series bases differ."})
        with (patch("hidrelay_gui.wheel_connection", return_value=WheelConnection(())),
              patch("hidrelay_gui.bridge_lock_held", return_value=False),
              patch("hidrelay_gui.scan_usb", return_value=[evo])):
            self.window.start_wheel_monitor()
            self.window.wheel_monitor.stop()
            self.window._checked_connection = None
            self.window.poll_wheel()
        self.assertEqual(self.window.wheel_status.text(), "SIMAGIC EVO Ultra. Force feedback unavailable.")
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertEqual(self.window.wheel_check.state(), QProcess.ProcessState.NotRunning)

    def test_experimental_tier_needs_confirmed_opt_in_saved_per_descriptor(self):
        self.check_wheel()
        self.assertTrue(self.window.experimental_ffb.isVisible())
        self.assertFalse(self.window.start_button.isEnabled())
        with patch("hidrelay_gui.QMessageBox.warning", return_value=QMessageBox.StandardButton.No):
            self.window.experimental_ffb.click()
        self.assertFalse(self.window.experimental_ffb.isChecked())
        self.assertFalse(self.window.start_button.isEnabled())
        self.allow_experimental()
        self.assertTrue(self.window.start_button.isEnabled())
        self.check_wheel()
        self.assertTrue(self.window.experimental_ffb.isChecked())
        self.write_probe(dict(self.report, descriptor_sha256="b" * 64))
        self.check_wheel()
        self.assertFalse(self.window.experimental_ffb.isChecked())
        self.assertFalse(self.window.start_button.isEnabled())
        self.write_probe(dict(self.report, model="Alpha Ultimate", verified=True, ffb_tier="verified"))
        self.check_wheel()
        self.assertFalse(self.window.experimental_ffb.isVisible())
        self.assertTrue(self.window.start_button.isEnabled())

    def test_evo_and_unknown_devices_are_named_without_force_feedback(self):
        evo = {"kind": "base", "name": "EVO Pro", "family": "evo_pro", "usb_id": "3670:0501",
               "ffb_reason": "EVO-series bases use a different protocol."}
        self.write_probe({"error": IDENTIFICATION_ERROR, "recognized": [evo]}, exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.copy_report_button.isEnabled())
        self.assertEqual(self.window.wheel_status.text(), "SIMAGIC EVO Pro. Force feedback unavailable.")
        self.assertIn("different protocol", self.window.wheel_status.toolTip())
        self.assertFalse(self.window.start_button.isEnabled())
        self.assertFalse(self.window.experimental_ffb.isVisible())
        unknown = {"kind": "unknown", "name": "unrecognized SIMAGIC device", "usb_id": "3670:0999"}
        self.write_probe({"error": IDENTIFICATION_ERROR, "recognized": [unknown]}, exit_code=1)
        self.window.check_button.click()
        self.wait_for(lambda: self.window.wheel_status.text().startswith("Unrecognized"))
        self.assertFalse(self.window.start_button.isEnabled())

    def test_close_cancels_in_progress_wheel_check(self):
        self.probe.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
        self.window.check_button.click()
        self.window.close()
        self.wait_for(lambda: not self.window.isVisible())
        self.assertEqual(self.window.wheel_check.state(), QProcess.ProcessState.NotRunning)


if __name__ == "__main__":
    unittest.main()
