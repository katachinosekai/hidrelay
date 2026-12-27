"""HIDRelay: configure and monitor the local SIMAGIC force-feedback bridge."""

import argparse
import codecs
import json
from pathlib import Path
import re
import shlex
import sys

from PySide6.QtCore import QProcess, QTimer, Qt
from PySide6.QtGui import QFontDatabase, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from app_dirs import APP_NAME, migrate_quietly
from bridge_state import bridge_lock_held
from rim_diagram_widget import RimWidget
import gts_lighting
import rim_capture
import hotplug
from device_consent import experimental_ffb_enabled, set_experimental_ffb
from device_registry import BASES, scan_usb
from setting_help import InfoButton, add_help_row
from setup_requirements import wheel_connection
from update_widget import UpdateWidget
from wheelbase_widget import WheelbaseWidget


WHEEL_OPTIONS = (
    ("Native wheel identity", "--native-identity"),
    ("Legacy virtual (Steam hides physical wheel)", "--hide-physical"),
    ("Legacy virtual (Steam shows physical wheel)", "--virtual-identity"),
)
FORCE_OPTIONS = (
    ("Full force feedback", None),
    ("20% firmware gain limit (test)", "--trial"),
)
FORCE_TOOLTIPS = {
    None: "Uses full-range force feedback with gain controlled by the game.",
    "--trial": "Full-range force feedback with a temporary 20% wheelbase gain ceiling.",
}
FORCE_DEFAULT_HINT = ("Full force feedback is the default for every Alpha-series wheelbase. "
                      "Models not physically tested need the experimental opt-in first.")
PROTON_OPTIONS = (
    ("Logging", "PROTON_LOG=1", "Write a Proton log for this Steam game."),
    ("OpenGL fallback (WineD3D)", "PROTON_USE_WINED3D=1",
     "Use WineD3D to translate Direct3D 9, 10, and 11 to OpenGL."),
    ("Disable Fsync", "PROTON_NO_FSYNC=1", "Disable futex-based synchronization in Proton."),
    ("Disable NTSync", "PROTON_NO_NTSYNC=1", "Disable the NTSync kernel interface in Proton."),
    ("Disable Xalia", "PROTON_USE_XALIA=0", "Disable Xalia's controller navigation for Windows menus and dialogs."),
)
GTS_RPM_AUTOMATIC = "auto"
GTS_RPM_OFF = "off"
GTS_RPM_OPTIONS = (
    ("Automatic (detect game)", GTS_RPM_AUTOMATIC),
    ("Off", GTS_RPM_OFF),
    ("Assetto Corsa", "ac"),
    ("F1 (2022-2025)", "f1"),
    ("Forza (Data Out)", "forza"),
    ("DiRT Rally 2.0", "dirt-rally-2"),
    ("EA SPORTS WRC (experimental)", "ea-wrc"),
    ("OutGauge (LFS, BeamNG)", "outgauge"),
    ("Custom telemetry (port 20800)", "custom"),
)
GTS_DRS_OPEN = "open"
GTS_DRS_OPTIONS = (
    ("DRS open", GTS_DRS_OPEN),
    ("DRS allowed", "allowed"),
)
# Sources whose telemetry the DRS choice can apply to (Automatic may detect F1).
GTS_DRS_SOURCES = (None, GTS_RPM_AUTOMATIC, "f1")
COMPATIBILITY_MODELS = tuple(base.name for base in BASES if base.protocol == "alpha")
FFB_TIERS = ("verified", "experimental", "unavailable")
IDENTIFICATION_ERROR = ("Could not identify a single original SIMAGIC Alpha-series wheelbase. "
                        "Check normal USB mode and device read access.")
CHECK_TIMEOUT_MS = 5000
WHEEL_POLL_MS = 750
WHEEL_NODE_WAIT_POLLS = 4
STOP_GRACE_MS = 3000


def default_runner(script):
    adjacent = script.with_name("hidrelay-run")
    installed = Path.home() / ".local/bin/hidrelay-run"
    if installed.is_file() and installed.resolve() == adjacent.resolve():
        return installed
    return adjacent


def steam_command(runner, wheel, force, *, mangohud, gamemode, obs, proton_options=(),
                  gts_rpm=None, gts_max_rpm=None, gts_drs=None):
    words = ["MANGOHUD=1"] if mangohud else []
    words.extend(proton_options)
    # Split Steam's placeholder at a shell quote boundary if it appears in the path.
    runner_word = '"%"command%'.join(shlex.quote(part) for part in str(runner).split("%command%"))
    words.append(runner_word)
    if wheel != "--native-identity":
        words.append(wheel)
    if force is not None:
        words.append(force)
    if gts_rpm == GTS_RPM_OFF:
        words.append("--no-gts-rpm")
    elif gts_rpm not in (None, GTS_RPM_AUTOMATIC):
        words.extend(("--gts-rpm", gts_rpm))
    if gts_rpm not in (None, GTS_RPM_OFF) and gts_max_rpm:
        words.extend(("--gts-max-rpm", str(gts_max_rpm)))
    if gts_rpm in GTS_DRS_SOURCES and gts_drs not in (None, GTS_DRS_OPEN):
        words.extend(("--gts-drs", gts_drs))
    words.append("--")
    if gamemode:
        words.append("gamemoderun")
    if obs:
        words.append("obs-gamecapture")
    words.append("%command%")
    return " ".join(words)


def probe_arguments(probe, wheel, force):
    arguments = [str(probe), "--gui-session", "--live", "--grab", "--timeout", "0", "--dkms-force"]
    if force == "--trial":
        arguments.append(force)
    if wheel == "--native-identity":
        arguments.append(wheel)
    return arguments


def public_compatibility_report(report):
    """Keep only the documented fields that are safe to share."""
    if not isinstance(report, dict) or report.get("model") not in COMPATIBILITY_MODELS:
        raise ValueError("Invalid wheel model")
    if report.get("usb_id") != "0483:0522":
        raise ValueError("Invalid USB ID")
    safe_report = {"model": report["model"], "usb_id": report["usb_id"]}
    for key, pattern in (("usb_revision", r"[0-9a-f]{4}"),
                         ("descriptor_sha256", r"[0-9a-f]{64}")):
        value = report.get(key)
        if value is not None and (not isinstance(value, str) or not re.fullmatch(pattern, value)):
            raise ValueError(f"Invalid {key}")
        safe_report[key] = value
    for key in ("verified", "output_matches", "trial_allowed"):
        if not isinstance(report.get(key), bool):
            raise ValueError(f"Invalid {key}")
        safe_report[key] = report[key]
    if "ffb_tier" in report:
        if report["ffb_tier"] not in FFB_TIERS or not isinstance(report.get("ffb_reason"), str):
            raise ValueError("Invalid force feedback tier")
        if report.get("family") is not None and not isinstance(report["family"], str):
            raise ValueError("Invalid family")
        safe_report.update(family=report.get("family"), ffb_tier=report["ffb_tier"],
                           ffb_reason=report["ffb_reason"][:300])
    return safe_report


def bridge_log_status(line):
    """Map a bridge log line to the bridge status it announces, if any."""
    if line == "READY" or " READY name=" in line or f" {hotplug.RECONNECTED} " in line:
        return "Ready"
    if f" {hotplug.DISCONNECTED}: " in line:
        return "Wheel disconnected. Motor output stopped; waiting for the same wheel…"
    if f" {hotplug.REJECTED}: " in line:
        return "Wheel disconnected. A different or unverified wheel was not attached."
    return None


def ffb_tier(report):
    """Registry tier; older reports infer it from the verified and layout flags."""
    if "ffb_tier" in report:
        return report["ffb_tier"]
    if not report["trial_allowed"]:
        return "unavailable"
    return "verified" if report["verified"] else "experimental"


def recognized_devices(result):
    """Validated read-only recognitions that accompany an identification error."""
    devices = result.get("recognized") if isinstance(result, dict) else None
    if not isinstance(devices, list):
        return []
    safe = []
    for device in devices[:8]:
        if (isinstance(device, dict) and device.get("kind") in ("base", "rim", "unknown")
                and isinstance(device.get("name"), str) and len(device["name"]) <= 80
                and (device.get("ffb_reason") is None or isinstance(device["ffb_reason"], str))):
            safe.append({"kind": device["kind"], "name": device["name"],
                         "ffb_reason": (device.get("ffb_reason") or "")[:300] or None})
    return safe


def recognition_result(devices):
    """Status label and report for SIMAGIC devices that have no Alpha profile."""
    bases = [device for device in devices if device["kind"] == "base"]
    if len(bases) == 1:
        base = bases[0]
        return (f"SIMAGIC {base['name']}. Force feedback unavailable.",
                {"error": base["ffb_reason"] or IDENTIFICATION_ERROR, "recognized": devices})
    if devices and all(device["kind"] == "unknown" for device in devices):
        return ("Unrecognized SIMAGIC device. Force feedback unavailable.",
                {"error": IDENTIFICATION_ERROR, "recognized": devices})
    return None


def scanned_devices():
    try:
        return recognized_devices({"recognized": [
            device.public() for device in scan_usb()
            if device.kind != "base" or device.family_key is None or device.ffb_reason is not None]})
    except OSError:
        return []


class BridgeWindow(QWidget):
    def __init__(self, probe, runner):
        super().__init__()
        self.probe = probe
        self.runner = runner
        self.closing = False
        self.stopping = False
        self.pending_line = ""
        self.decoder = self.new_decoder()
        self.compatibility_report = None
        self.load_settings_after_check = False
        self._wheel_observation = None
        self._checked_connection = None
        self._wheel_node_wait = 0
        self.wheel_monitor = QTimer(self, interval=WHEEL_POLL_MS)
        self.wheel_monitor.timeout.connect(self.poll_wheel)

        self.bridge = QProcess(self)
        self.bridge.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.bridge.started.connect(self.bridge_started)
        self.bridge.readyReadStandardOutput.connect(self.read_bridge_log)
        self.bridge.errorOccurred.connect(self.bridge_error)
        self.bridge.finished.connect(self.bridge_finished)
        self.stop_timer = QTimer(self, singleShot=True)
        self.stop_timer.timeout.connect(self.terminate_bridge)
        self.kill_timer = QTimer(self, singleShot=True)
        self.kill_timer.timeout.connect(self.kill_bridge)
        self.wheel_check = QProcess(self)
        self.wheel_check.finished.connect(self.wheel_check_finished)
        self.wheel_check.errorOccurred.connect(self.wheel_check_error)
        self.check_timer = QTimer(self, singleShot=True)
        self.check_timer.timeout.connect(self.wheel_check.kill)

        self.setWindowTitle(APP_NAME)
        self.resize(900, 760)
        tabs = QTabWidget()
        QVBoxLayout(self).addWidget(tabs)
        bridge_tab = QWidget()
        tabs.addTab(bridge_tab, "Bridge")
        layout = QVBoxLayout(bridge_tab)
        self.wheelbase_settings = WheelbaseWidget()
        tabs.addTab(self.wheelbase_settings, "Wheelbase Settings")
        # One Lighting tab: the mounted rim drawn live, with its lighting controls beside it.
        self.rim = RimWidget()
        # One opt-in offer per rim model with a capture-needed part (tier B/C, the FX logo) or unrecognized.
        self.rim.capture_offers = True
        # Captures read the profile through the lighting code (read-only, behind the wheel-access lock).
        rim_capture.set_collector(gts_lighting.collect_capture)
        self.gts_lighting = self.rim.lighting
        tabs.addTab(self.rim, "Lighting")
        self.app_updates = UpdateWidget()
        tabs.addTab(self.app_updates, "Updates")

        local_group = QGroupBox("Run from the GUI")
        local_layout = QFormLayout(local_group)
        local_layout.addRow(QLabel("Start and stop the bridge here while the app is open.", wordWrap=True))
        self.wheel = self.make_combo(WHEEL_OPTIONS)
        self.force = self.make_combo(FORCE_OPTIONS)
        add_help_row(local_layout, "&Wheel identity", self.wheel,
                     "Choose how the virtual wheel appears to the game and whether Steam hides the physical wheel.")
        self.force_help = add_help_row(local_layout, "&Force mapping", self.force, FORCE_DEFAULT_HINT)
        self.wheel_status = QLabel("Wheel compatibility unchecked")
        self.wheel_status.setAccessibleName("Wheel compatibility status")
        self.wheel_status.setWordWrap(True)
        self.check_button = QPushButton("C&heck wheel")
        self.check_button.clicked.connect(self.check_wheel)
        self.copy_report_button = QPushButton("Copy compatibility report")
        self.copy_report_button.clicked.connect(self.copy_compatibility_report)
        check_actions = QHBoxLayout()
        check_actions.addWidget(self.wheel_status, 1)
        check_actions.addWidget(self.check_button)
        check_actions.addWidget(self.copy_report_button)
        local_layout.addRow(check_actions)
        self.experimental_ffb = QCheckBox("Allow e&xperimental force feedback on this wheelbase")
        self.experimental_ffb.setToolTip(
            "This model's output layout matches, but HIDRelay has not tested force feedback on it. "
            "The choice is saved for this exact wheelbase descriptor.")
        self.experimental_ffb.setVisible(False)
        self.experimental_ffb.toggled.connect(self.toggle_experimental_ffb)
        local_layout.addRow(self.experimental_ffb)

        self.status = QLabel("Stopped")
        self.status.setAccessibleName("Bridge status")
        self.start_button = QPushButton("&Start")
        self.start_button.clicked.connect(self.start_bridge)
        self.stop_button = QPushButton("S&top")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_bridge)
        actions = QHBoxLayout()
        actions.addWidget(self.status, 1)
        actions.addWidget(self.start_button)
        actions.addWidget(self.stop_button)
        local_layout.addRow(actions)
        layout.addWidget(local_group)

        steam_group = QGroupBox("Steam launch options")
        steam_layout = QVBoxLayout(steam_group)
        steam_layout.addWidget(QLabel(
            "Copy the command into the game's Steam Launch Options to run the bridge in the background.",
            wordWrap=True,
        ))
        layout.addWidget(steam_group)

        helpers_group = QGroupBox("Steam Helpers")
        helpers_layout = QVBoxLayout(helpers_group)
        self.mangohud = QCheckBox("MangoHud")
        self.gamemode = QCheckBox("GameMode")
        self.obs = QCheckBox("OBS Game Capture")
        for option in (self.mangohud, self.gamemode, self.obs):
            option.toggled.connect(self.update_command)
            helpers_layout.addWidget(option)
        helpers_layout.addStretch()

        proton_group = QGroupBox("Proton Options")
        proton_layout = QGridLayout(proton_group)
        self.proton_options = {}
        for index, (label, assignment, tooltip) in enumerate(PROTON_OPTIONS):
            option = QCheckBox(label)
            option.toggled.connect(self.update_command)
            row, column = divmod(index, 2)
            proton_layout.addWidget(option, row, column * 2)
            proton_layout.addWidget(InfoButton(label, tooltip), row, column * 2 + 1)
            self.proton_options[assignment] = option

        launch_options = QHBoxLayout()
        launch_options.addWidget(helpers_group)
        launch_options.addWidget(proton_group, 1)
        steam_layout.addLayout(launch_options)

        self.gts_rpm_game = self.make_combo(GTS_RPM_OPTIONS)
        rpm_label = QLabel("&RPM lights")
        rpm_label.setBuddy(self.gts_rpm_game)
        self.rpm_help = InfoButton(
            "RPM lights", "Uses game telemetry to drive the GTS shift LEDs at the wheel's saved thresholds "
            "and trigger supported button effects. Automatic picks the reader from the game's Steam ID "
            "(Assetto Corsa, F1 22-25, Forza Motorsport and Horizon 4/5, DiRT Rally 2.0, EA SPORTS WRC, "
            "BeamNG.drive) and leaves the lights off for other games; choose a game to force it, or Off. "
            "All but Assetto Corsa need UDP telemetry switched on in the game's own settings. "
            "Custom telemetry listens on 127.0.0.1 port 20800 for JSON packets from your own helper "
            "(format: github.com/katachinosekai/hidrelay/blob/main/docs/telemetry-input.md); Automatic never picks it.",
        )
        self.gts_max_rpm = QSpinBox()
        self.gts_max_rpm.setRange(0, 30000)
        self.gts_max_rpm.setSpecialValueText("Automatic")
        self.gts_max_rpm.setSuffix(" RPM")
        self.redline_label = QLabel("&Fallback redline")
        self.redline_label.setBuddy(self.gts_max_rpm)
        self.redline_help = InfoButton(
            "Fallback redline", "Sets the RPM that counts as 100% for the shift LEDs "
            "when the car's redline is unavailable from the game's telemetry (always for OutGauge, "
            "and for custom packets without a redline).",
        )
        self.gts_drs = self.make_combo(GTS_DRS_OPTIONS)
        self.drs_label = QLabel("&DRS light")
        self.drs_label.setBuddy(self.gts_drs)
        self.drs_help = InfoButton(
            "DRS light", "F1 only: choose what lights the GTS DRS button. DRS open lights it while the "
            "DRS flap is open; DRS allowed lights it whenever the game says DRS may be used. "
            "Available with Automatic or F1.",
        )
        rpm_options = QHBoxLayout()
        rpm_options.addWidget(rpm_label)
        rpm_options.addWidget(self.gts_rpm_game, 1)
        rpm_options.addWidget(self.rpm_help)
        rpm_options.addWidget(self.redline_label)
        rpm_options.addWidget(self.gts_max_rpm)
        rpm_options.addWidget(self.redline_help)
        rpm_options.addWidget(self.drs_label)
        rpm_options.addWidget(self.gts_drs)
        rpm_options.addWidget(self.drs_help)
        steam_layout.addLayout(rpm_options)

        self.command = QLineEdit(readOnly=True)
        self.command.setAccessibleName("Steam launch command")
        self.command.setMinimumWidth(0)
        command_label = QLabel("Steam &launch command")
        command_label.setBuddy(self.command)
        self.copy_button = QPushButton("&Copy")
        self.copy_button.clicked.connect(self.copy_command)
        copy_row = QHBoxLayout()
        copy_row.addWidget(command_label)
        copy_row.addWidget(self.command, 1)
        copy_row.addWidget(self.copy_button)
        steam_layout.addLayout(copy_row)

        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=2000)
        self.log.setAccessibleName("Bridge log")
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setStyleSheet("QPlainTextEdit { background: #181b20; color: #e1e5eb; }")
        log_label = QLabel("Bridge &log")
        log_label.setBuddy(self.log)
        layout.addWidget(log_label)
        layout.addWidget(self.log, 1)
        self.wheel.currentIndexChanged.connect(self.update_command)
        self.force.currentIndexChanged.connect(self.update_command)
        self.gts_rpm_game.currentIndexChanged.connect(self.update_command)
        self.gts_max_rpm.valueChanged.connect(self.update_command)
        self.gts_drs.currentIndexChanged.connect(self.update_command)
        self.bridge.stateChanged.connect(self.update_actions)
        self.wheel_check.stateChanged.connect(self.update_actions)
        self.wheelbase_settings.busy_changed.connect(self.update_actions)
        self.gts_lighting.busy_changed.connect(self.update_actions)
        self.app_updates.busy_changed.connect(self.update_actions)
        tabs.currentChanged.connect(self.tab_changed)
        self.update_command()

    def tab_changed(self, index):
        active = self.findChild(QTabWidget).widget(index) is self.rim
        if active:
            self.rim.start_monitor()   # read-only; first shown, then kept running for the rim guard
        self.gts_lighting.set_tab_active(active)

    @staticmethod
    def new_decoder():
        return codecs.getincrementaldecoder("utf-8")(errors="replace")

    @staticmethod
    def make_combo(options):
        combo = QComboBox()
        for label, argument in options:
            combo.addItem(label, argument)
        return combo

    def update_command(self):
        detail = FORCE_TOOLTIPS[self.force.currentData()]
        self.force_help.set_help(f"{detail} {FORCE_DEFAULT_HINT}")
        proton_options = [assignment for assignment, option in self.proton_options.items()
                          if option.isChecked()]
        gts_rpm = self.gts_rpm_game.currentData()
        rpm_on = gts_rpm != GTS_RPM_OFF
        self.gts_max_rpm.setEnabled(rpm_on)
        self.redline_label.setEnabled(rpm_on)
        drs_on = gts_rpm in GTS_DRS_SOURCES
        self.gts_drs.setEnabled(drs_on)
        self.drs_label.setEnabled(drs_on)
        command = steam_command(self.runner, self.wheel.currentData(), self.force.currentData(),
                                mangohud=self.mangohud.isChecked(),
                                gamemode=self.gamemode.isChecked(), obs=self.obs.isChecked(),
                                proton_options=proton_options, gts_rpm=gts_rpm,
                                gts_max_rpm=self.gts_max_rpm.value(), gts_drs=self.gts_drs.currentData())
        self.command.setText(command)
        self.command.setCursorPosition(0)
        self.copy_button.setText("&Copy")
        self.update_actions()

    def update_actions(self):
        processes_idle = all(process.state() == QProcess.ProcessState.NotRunning
                             for process in (self.bridge, self.wheel_check))
        controls_available = processes_idle and not self.app_updates.busy and not self.closing
        self.wheelbase_settings.set_available(controls_available and not self.gts_lighting.busy)
        self.gts_lighting.set_available(controls_available and not self.wheelbase_settings.busy)
        idle = controls_available and not self.wheelbase_settings.busy and not self.gts_lighting.busy
        report = self.compatibility_report
        compatibility_blocked = (report is not None
                                 and (report.get("trial_allowed") is not True
                                      or (report.get("model") and ffb_tier(report) == "experimental"
                                          and not self.experimental_ffb.isChecked())))
        connection = self._wheel_observation
        pending = connection is not None and connection != self._checked_connection
        access_blocked = connection is not None and bool(connection.permissions)
        self.start_button.setEnabled(idle and not self.closing and not compatibility_blocked
                                     and not pending and not access_blocked)
        self.check_button.setEnabled(idle and not self.closing)
        self.copy_report_button.setEnabled(self.compatibility_report is not None
                                           and not pending
                                           and self.wheel_check.state() == QProcess.ProcessState.NotRunning)

    def start_wheel_monitor(self):
        self._wheel_observation = wheel_connection()
        self._wheel_node_wait = WHEEL_NODE_WAIT_POLLS
        self.wheel_monitor.start()

    def poll_wheel(self):
        if self.closing:
            return
        connection = wheel_connection()
        if connection is None:
            return
        if connection != self._wheel_observation:
            self._wheel_observation = connection
            self._wheel_node_wait = WHEEL_NODE_WAIT_POLLS
            self.wheel_status.setText("Wheel connection changed. Waiting to refresh…")
            self.wheel_status.setToolTip("")
            self.update_actions()
            return
        if connection == self._checked_connection or not self.check_button.isEnabled():
            return
        if connection.waiting_for_nodes and self._wheel_node_wait:
            self._wheel_node_wait -= 1
            return
        try:
            if bridge_lock_held():
                return
        except OSError:
            return
        if connection.devices:
            self.check_wheel()
        else:
            self._checked_connection = connection
            message = "No supported SIMAGIC wheel connected."
            self.show_compatibility_result(*recognition_result(scanned_devices()) or (message, {"error": message}))

    def copy_command(self):
        QApplication.clipboard().setText(self.command.text())
        self.copy_button.setText("Copied")

    def check_wheel(self, *, load_settings=False):
        if not self.check_button.isEnabled():
            return
        self.load_settings_after_check = load_settings
        self._checked_connection = self._wheel_observation
        self.wheel_status.setText("Checking wheel…")
        self.wheel_status.setToolTip("")
        self.copy_report_button.setText("Copy compatibility report")
        self.check_timer.start(CHECK_TIMEOUT_MS)
        self.wheel_check.start(sys.executable, [str(self.probe), "--compatibility-report"])

    def show_compatibility_result(self, label, report):
        load_settings = self.load_settings_after_check
        self.load_settings_after_check = False
        connection = self._wheel_observation
        if connection is not None and connection != self._checked_connection and not self.closing:
            return
        details = [report["error"]] if report.get("error") else []
        if connection is not None:
            if connection.permissions:
                label = f"{label} Device access required."
                details.append("Allow access to " + " and ".join(
                    {"wheel": "the SIMAGIC wheel", "uinput": "the virtual input device"}[key]
                    for key in connection.permissions
                ) + ".")
            details.extend(connection.notices)
        self.wheel_status.setText(label)
        self.wheel_status.setToolTip("\n".join(details))
        self.compatibility_report = report
        if not (report.get("model") and ffb_tier(report) == "experimental"):
            self.show_experimental_choice(None)
        self.update_actions()
        if self.closing:
            QTimer.singleShot(0, self.close)
        elif load_settings and report.get("verified") and report.get("trial_allowed"):
            self.wheelbase_settings.refresh()

    def wheel_check_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.check_timer.stop()
            self.show_compatibility_result("Could not start wheel check",
                                           {"error": "Could not start wheel check"})

    def wheel_check_finished(self, exit_code, exit_status):
        self.check_timer.stop()
        try:
            if exit_status != QProcess.ExitStatus.NormalExit:
                raise ValueError("Wheel check did not exit normally")
            result = json.loads(bytes(self.wheel_check.readAllStandardOutput()))
            if isinstance(result, dict) and result.get("error") == IDENTIFICATION_ERROR:
                self.show_compatibility_result(*recognition_result(recognized_devices(result))
                                               or ("Wheel could not be identified", {"error": IDENTIFICATION_ERROR}))
                return
            report = public_compatibility_report(result)
            if exit_code and report["trial_allowed"]:
                raise ValueError("Wheel check failed")
        except ValueError:
            self.show_compatibility_result("Wheel check failed", {"error": "Wheel check failed"})
            return
        model = report["model"]
        tier = ffb_tier(report)
        if not report["trial_allowed"] and not report["output_matches"]:
            label = f"{model}. Output layout mismatch. Alpha compatibility unavailable."
        elif not report["trial_allowed"] or tier == "unavailable":
            label = f"{model}. Alpha compatibility unavailable."
        elif tier == "verified":
            label = f"{model}. Verified compatibility."
        else:
            label = f"{model}. Experimental: output layout validated, not physically tested."
        self.show_experimental_choice(report if tier == "experimental" else None)
        self.show_compatibility_result(label, report)

    def show_experimental_choice(self, report):
        self.experimental_ffb.blockSignals(True)
        self.experimental_ffb.setChecked(report is not None and experimental_ffb_enabled(report))
        self.experimental_ffb.blockSignals(False)
        self.experimental_ffb.setVisible(report is not None)

    def toggle_experimental_ffb(self, checked):
        report = self.compatibility_report
        if report is None or ffb_tier(report) != "experimental":
            self.show_experimental_choice(None)
            return
        if checked:
            answer = QMessageBox.warning(
                self, "Experimental force feedback",
                f"Force feedback on the {report['model']} is experimental. Its output layout matches the "
                "tested Alpha Ultimate, but HIDRelay has not been tested on this model. Keep the base "
                "power switch within reach. Allow experimental force feedback for this wheelbase?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            checked = answer == QMessageBox.StandardButton.Yes
        try:
            set_experimental_ffb(report, checked)
        except (OSError, ValueError):
            checked = False
        self.show_experimental_choice(report)
        self.update_actions()

    def copy_compatibility_report(self):
        if self.compatibility_report is not None:
            QApplication.clipboard().setText(json.dumps(self.compatibility_report, indent=2))
            self.copy_report_button.setText("Report copied")

    def start_bridge(self):
        if not self.start_button.isEnabled():
            return
        self.pending_line = ""
        self.decoder = self.new_decoder()
        self.stopping = False
        self.status.setText("Starting…")
        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.wheel.setEnabled(False)
        self.force.setEnabled(False)
        self.append_log("Starting local bridge…")
        arguments = probe_arguments(self.probe, self.wheel.currentData(), self.force.currentData())
        self.bridge.start(sys.executable, arguments)

    def bridge_started(self):
        if self.stopping:
            self.bridge.closeWriteChannel()

    def stop_bridge(self):
        if self.stopping or self.bridge.state() == QProcess.ProcessState.NotRunning:
            return
        self.stopping = True
        self.status.setText("Stopping…")
        self.stop_button.setEnabled(False)
        if self.bridge.state() == QProcess.ProcessState.Running:
            self.bridge.closeWriteChannel()
        self.stop_timer.start(STOP_GRACE_MS)

    def terminate_bridge(self):
        if self.bridge.state() != QProcess.ProcessState.NotRunning:
            self.append_log("Bridge did not stop after closing stdin. Sending SIGTERM.")
            self.bridge.terminate()
            self.kill_timer.start(STOP_GRACE_MS)

    def kill_bridge(self):
        if self.bridge.state() != QProcess.ProcessState.NotRunning:
            self.append_log("Bridge did not exit after SIGTERM. Sending SIGKILL.")
            self.bridge.kill()

    def append_log(self, line):
        scroll = self.log.verticalScrollBar()
        follow = scroll.value() == scroll.maximum()
        self.log.appendPlainText(line)
        if follow:
            self.log.moveCursor(QTextCursor.MoveOperation.End)

    def read_bridge_log(self, *, final=False):
        payload = bytes(self.bridge.readAllStandardOutput())
        decoded = self.pending_line + self.decoder.decode(payload, final=final)
        lines = decoded.split("\n")
        self.pending_line = lines.pop()
        if final and self.pending_line:
            lines.append(self.pending_line)
            self.pending_line = ""
        if lines:
            lines = [line.removesuffix("\r") for line in lines]
            self.append_log("\n".join(lines))
            if not self.stopping:
                status = None
                for line in lines:
                    status = bridge_log_status(line) or status
                if status is not None:
                    self.status.setText(status)

    def bridge_error(self, error):
        self.append_log(self.bridge.errorString())
        if error == QProcess.ProcessError.FailedToStart:
            self.reset_controls("Could not start")

    def bridge_finished(self, exit_code, exit_status):
        self.read_bridge_log(final=True)
        if exit_status == QProcess.ExitStatus.CrashExit:
            self.append_log("Bridge exited unexpectedly.")
            self.reset_controls("Bridge failed")
        elif exit_code != 0:
            self.append_log(f"Bridge exited with status {exit_code}.")
            self.reset_controls("Bridge failed")
        else:
            self.reset_controls("Stopped")

    def reset_controls(self, status):
        self.stop_timer.stop()
        self.kill_timer.stop()
        self.stopping = False
        self.status.setText(status)
        self.stop_button.setEnabled(False)
        self.wheel.setEnabled(True)
        self.force.setEnabled(True)
        self.update_actions()
        if self.closing:
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event):
        if self.wheelbase_settings.busy or self.gts_lighting.busy or self.app_updates.busy:
            event.ignore()
            return
        if all(process.state() == QProcess.ProcessState.NotRunning
               for process in (self.bridge, self.wheel_check)):
            self.wheel_monitor.stop()
            self.rim.stop_monitor()
            super().closeEvent(event)
        else:
            event.ignore()
            self.closing = True
            self.stop_bridge()
            if self.wheel_check.state() != QProcess.ProcessState.NotRunning:
                self.wheel_check.kill()


def absolute_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("provide an absolute path")
    return path


def main(argv=None):
    script = Path(__file__).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=absolute_path, default=script.with_name("wheel_probe.py"))
    parser.add_argument("--runner", type=absolute_path, default=default_runner(script))
    arguments = parser.parse_args(argv)
    app = QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("hidrelay")
    window = BridgeWindow(arguments.probe, arguments.runner)
    window.show()
    window.start_wheel_monitor()
    window.check_wheel(load_settings=True)
    return app.exec()


if __name__ == "__main__":
    migrate_quietly()
    sys.exit(main())
