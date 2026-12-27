"""Verify the desktop bootstrap with fake prompts and a fake setup helper."""

from collections import namedtuple
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import fcntl
import hashlib
import io
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import setup_bootstrap as setup


Status = namedtuple("Status", "missing permissions notices", defaults=((), (), ()))


class FakeDialogs:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.questions = []
        self.information = []
        self.updates = []

    def confirm(self, message, label):
        self.questions.append((message, label))
        return next(self.answers)

    def inform(self, message):
        self.information.append(message)

    @contextmanager
    def progress(self, path):
        yield self.updates.append


class SetupBootstrapChecks(unittest.TestCase):
    def setUp(self):
        accessible = patch.object(setup.os, "access", return_value=True)
        accessible.start()
        self.addCleanup(accessible.stop)
        self.enterContext(patch.object(setup, "supports_dnf", return_value=False))
        self.enterContext(patch.object(setup, "in_container", return_value=False))
        self.enterContext(patch.object(setup, "udevadm_command", return_value=Path("/usr/bin/udevadm")))
        self.outdated = self.enterContext(patch.object(setup, "outdated_rules", return_value=()))

    def test_check_setup_lists_issues_without_launching_or_prompting(self):
        status = Status(("pyside6",), ("wheel",), ("Reconnect your wheel.",))
        output = io.StringIO()
        with (
            patch.object(setup, "check_requirements", return_value=status),
            patch.object(setup, "DesktopDialogs") as dialogs,
            patch.object(setup, "launch_gui") as launch,
            redirect_stdout(output),
        ):
            self.assertEqual(setup.main(["--check-setup"]), 1)
        self.assertEqual(output.getvalue(), "missing: pyside6\npermissions: wheel\nnotice: Reconnect your wheel.\n")
        dialogs.assert_not_called()
        launch.assert_not_called()

    def test_normal_launch_and_help_preserve_gui_arguments(self):
        for args in (["--probe", "/tmp/probe tool", "--runner", "/tmp/runner"], ["--help"]):
            with (
                self.subTest(args=args),
                patch.object(setup, "check_requirements", return_value=Status()),
                patch.object(setup.os, "execv", return_value=0) as execute,
            ):
                setup.main(args)
                execute.assert_called_once_with(sys.executable, [
                    sys.executable, str(setup.APP_DIR / "hidrelay_gui.py"), *args,
                ])

    def test_help_works_without_qt(self):
        output = io.StringIO()
        with (
            patch.object(setup, "check_requirements", return_value=Status(("pyside6",))),
            patch.object(setup, "DesktopDialogs") as dialogs,
            patch.object(setup, "launch_gui") as launch,
            redirect_stdout(output),
        ):
            self.assertEqual(setup.main(["--help"]), 0)
        self.assertIn("--probe", output.getvalue())
        dialogs.assert_not_called()
        launch.assert_not_called()

    def test_install_consent_lists_packages_and_cancel_leaves_system_alone(self):
        dialogs = FakeDialogs(False)
        with (
            patch.object(setup, "package_names", return_value=("python-pyside6", "bubblewrap")),
            patch.object(setup, "run_setup") as run,
        ):
            self.assertFalse(setup.prepare_desktop(Status(("pyside6", "bubblewrap")), dialogs))
        message, label = dialogs.questions[0]
        self.assertIn("python-pyside6, bubblewrap", message)
        self.assertIn("administrator approval", message)
        self.assertEqual(label, "Install requirements")
        run.assert_not_called()

    def test_install_and_permissions_require_individual_consent_and_recheck(self):
        dialogs = FakeDialogs(True, True)
        installed = Status(permissions=("wheel", "uinput"))
        with (
            patch.object(setup, "package_names", return_value=("python-pyside6",)),
            patch.object(setup, "trusted_setup_helper", return_value=True),
            patch.object(setup, "run_setup", return_value=(0, "/tmp/setup log")) as run,
            patch.object(setup, "check_requirements", side_effect=(installed, Status())) as check,
        ):
            self.assertTrue(setup.prepare_desktop(Status(("pyside6",)), dialogs))
        self.assertEqual(check.call_count, 2)
        self.assertEqual([call.args[:2] for call in run.call_args_list], [
            ("packages", ("pyside6",)), ("permissions", ("wheel", "uinput")),
        ])
        self.assertEqual([label for _, label in dialogs.questions], [
            "Install requirements", "Set up device access",
        ])
        self.assertIn("create virtual input devices", dialogs.questions[-1][0])
        self.assertIn("restart", dialogs.information[-1])

    def test_unsupported_distribution_does_not_prompt_or_elevate(self):
        dialogs = FakeDialogs()
        with patch.object(setup, "package_names", return_value=None), patch.object(setup, "run_setup") as run:
            self.assertFalse(setup.prepare_desktop(Status(("evdev",)), dialogs))
        self.assertFalse(dialogs.questions)
        self.assertIn("README", dialogs.information[0])
        run.assert_not_called()

    def test_denied_permission_stops_setup_and_allows_configuring_gui(self):
        status = Status(permissions=("wheel", "uinput"))
        for result in (126, 127):
            with self.subTest(result=result):
                dialogs = FakeDialogs(True)
                with (
                    patch.object(setup, "run_setup", return_value=(result, "/tmp/setup log")) as run,
                    patch.object(setup, "trusted_setup_helper", return_value=True),
                    patch.object(setup, "check_requirements", return_value=status),
                ):
                    self.assertTrue(setup.prepare_desktop(status, dialogs))
                run.assert_called_once_with("permissions", ("wheel", "uinput"), dialogs)
                self.assertIn("Still unavailable", dialogs.information[-1])

    def test_signed_permissions_use_one_prompt_and_no_separate_helper(self):
        status = Status(permissions=("wheel", "uinput"))
        source = setup.DEVICE_PERMISSIONS_PACKAGE
        dialogs = FakeDialogs(True)
        with (
            patch.object(setup, "permissions_package_source", return_value=source),
            patch.object(setup, "trusted_setup_helper", return_value=False),
            patch.object(setup, "check_requirements", return_value=Status()) as check,
            patch.object(setup, "run_setup", return_value=(0, "/tmp/setup log")) as run,
        ):
            self.assertTrue(setup.prepare_desktop(status, dialogs))
        run.assert_called_once_with("permissions-rpm", (source,), dialogs)
        check.assert_called_once_with()
        message, label = dialogs.questions[0]
        self.assertEqual(label, "Install device permissions")
        # The RPM is not signed by the build, so the prompt must not claim it is.
        self.assertNotIn("signed", message)
        self.assertNotIn("all local users", message)
        self.assertIn("hidraw", message)
        self.assertIn("/dev/uinput", message)
        self.assertIn("administrator approval", message)

    def test_canceling_device_package_or_already_installed_avoids_elevation(self):
        status = Status(permissions=("wheel",))
        for installed in (False, True):
            dialogs = FakeDialogs(False)
            with (
                self.subTest(installed=installed),
                patch.object(setup, "permissions_package_installed", return_value=installed),
                patch.object(setup, "permissions_package_source",
                             return_value=setup.DEVICE_PERMISSIONS_PACKAGE) as source,
                patch.object(setup, "check_requirements", return_value=status),
                patch.object(setup, "run_setup") as run,
            ):
                self.assertTrue(setup.prepare_desktop(status, dialogs))
                run.assert_not_called()
                if installed:
                    source.assert_not_called()
                    self.assertFalse(dialogs.questions)
                else:
                    self.assertEqual(len(dialogs.questions), 1)

    def test_failure_retry_requires_a_new_affirmative_action(self):
        dialogs = FakeDialogs(True, True)
        with patch.object(setup, "run_setup", side_effect=((1, "/tmp/first"), (0, "/tmp/second"))) as run:
            self.assertTrue(setup.request_setup(dialogs, "packages", ("evdev",), "Install?", "Install", "Done."))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(dialogs.questions[-1][1], "Retry setup")
        self.assertIn("/tmp/first", dialogs.questions[-1][0])
        self.assertIn("/tmp/second", dialogs.information[-1])

    def test_cancel_retry_does_not_run_helper_again(self):
        dialogs = FakeDialogs(True, False)
        with patch.object(setup, "run_setup", return_value=(1, "/tmp/first")) as run:
            self.assertFalse(setup.request_setup(dialogs, "packages", ("evdev",), "Install?", "Install", "Done."))
        run.assert_called_once_with("packages", ("evdev",), dialogs)

    def test_device_notices_are_visible_on_desktop(self):
        dialogs = FakeDialogs()
        self.assertTrue(setup.prepare_desktop(Status(notices=("First notice.", "Second notice.")), dialogs))
        self.assertEqual(dialogs.information, ["First notice.\n\nSecond notice."])

    def test_missing_desktop_never_grants_consent(self):
        with patch.dict(os.environ, clear=True), redirect_stderr(io.StringIO()) as output:
            self.assertFalse(setup.DesktopDialogs().confirm("Install packages?", "Install requirements"))
        self.assertIn("Zenity, KDialog, or PySide6", output.getvalue())

    def test_unavailable_zenity_falls_back_to_kdialog(self):
        dialogs = setup.DesktopDialogs()
        dialogs.backends = [("zenity", "/fake/zenity"), ("kdialog", "/fake/kdialog")]
        with patch.object(setup.subprocess, "run", side_effect=(FileNotFoundError(), Mock(returncode=0))) as run:
            self.assertTrue(dialogs.confirm("Need <resources>", "Install requirements"))
        command = run.call_args.args[0]
        self.assertEqual(command[0], "/fake/kdialog")
        self.assertIn("<p>Need &lt;resources&gt;</p>", command)
        self.assertIn("Install requirements", command)

    def test_graphical_session_without_external_dialog_programs_uses_qt(self):
        with (
            patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True),
            patch.object(setup.shutil, "which", return_value=None),
            patch.object(setup.DesktopDialogs, "_display_qt", return_value=False) as display,
        ):
            self.assertFalse(setup.DesktopDialogs().confirm("Allow?", "Allow"))
        display.assert_called_once_with("Allow?", "Allow")

    def test_setup_streams_helper_output_into_private_log_without_a_shell(self):
        dialogs = FakeDialogs()
        process = Mock()
        process.stdout = io.BytesIO(b"Starting setup.\nFinished setup.\n")
        process.wait.return_value = 0
        with (
            tempfile.TemporaryDirectory(prefix="setup check ") as state,
            patch.dict(os.environ, {"XDG_STATE_HOME": state}),
            patch.object(setup.subprocess, "Popen") as popen,
            patch.object(setup, "package_names", return_value=("python3-evdev",)),
        ):
            popen.return_value.__enter__.return_value = process
            result, path = setup.run_setup("packages", ("evdev",), dialogs)
            self.assertEqual(result, 0)
            self.assertEqual(stat.S_IMODE(Path(path).stat().st_mode), 0o600)
            self.assertEqual(Path(path).read_text(), "Starting setup.\nFinished setup.\n")
            self.assertEqual(dialogs.updates, ["Starting setup.\n", "Finished setup.\n"])
        popen.assert_called_once_with(
            ["/usr/bin/pkexec", "--disable-internal-agent", "/usr/bin/dnf",
             "--assumeyes", "install", "python3-evdev"], cwd="/", stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )

    def test_permission_setup_runs_only_the_system_helper(self):
        with (
            tempfile.TemporaryDirectory() as state,
            patch.dict(os.environ, {"XDG_STATE_HOME": state}),
            patch.object(setup, "trusted_setup_helper", return_value=True),
            patch.object(setup.subprocess, "Popen") as popen,
        ):
            process = popen.return_value.__enter__.return_value
            process.stdout = io.BytesIO()
            process.wait.return_value = 0
            self.assertEqual(setup.run_setup("permissions", ("wheel",), FakeDialogs())[0], 0)
        popen.assert_called_once_with(
            ["/usr/bin/pkexec", "--disable-internal-agent", "/usr/bin/python3", "-I", "-S",
             "/usr/local/libexec/simagic-bridge-setup.py", "permissions", "wheel"],
            cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )

    def test_bundled_permissions_run_through_sealed_stdin(self):
        snapshot = setup.permissions_source_snapshot()
        popen = MagicMock()
        process = popen.return_value.__enter__.return_value
        process.stdout = io.BytesIO()
        process.wait.return_value = 0

        def check_stdin(command, *, cwd, stdin, stdout, stderr):
            # The script never comes from a user-writable path: argv holds the
            # inline verifier and the pinned hash, stdin holds the helper.
            self.assertEqual(command, [setup.PKEXEC, "--disable-internal-agent", setup.SYSTEM_PYTHON,
                                       "-I", "-S", "-c", setup.VERIFY_AND_RUN, setup.SETUP_ADMIN_SHA256,
                                       "permissions", "uinput"])
            self.assertNotIn(str(setup.APP_DIR), " ".join(command))
            self.assertEqual(cwd, "/")
            self.assertEqual(stdout, subprocess.PIPE)
            self.assertEqual(stderr, subprocess.STDOUT)
            self.assertEqual(stdin.read(), snapshot)
            self.assertEqual(fcntl.fcntl(stdin, fcntl.F_GET_SEALS),
                             fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
            return popen.return_value

        popen.side_effect = check_stdin
        with (
            tempfile.TemporaryDirectory() as state,
            patch.dict(os.environ, {"XDG_STATE_HOME": state}),
            patch.object(setup.subprocess, "Popen", popen),
        ):
            self.assertEqual(setup.run_setup("permissions", ("uinput",), FakeDialogs(), snapshot=snapshot)[0], 0)
            popen.assert_called_once()
            popen.reset_mock()
            self.assertEqual(setup.run_setup("permissions", ("uinput",), FakeDialogs(),
                                             snapshot=snapshot + b"#")[0], 127)
            popen.assert_not_called()

    def test_pinned_hash_matches_the_bundled_helper(self):
        source = (setup.APP_DIR / "setup_admin.py").read_bytes()
        self.assertEqual(hashlib.sha256(source).hexdigest(), setup.SETUP_ADMIN_SHA256,
                         "Update SETUP_ADMIN_SHA256 in setup_bootstrap.py after changing setup_admin.py.")
        self.assertEqual(setup.permissions_source_snapshot(), source)
        self.assertNotIn("\n", setup.VERIFY_AND_RUN)

    def test_modified_bundled_helper_is_refused_before_any_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "setup_admin.py").write_bytes(
                (setup.APP_DIR / "setup_admin.py").read_bytes() + b"\n# changed\n")
            with patch.object(setup, "APP_DIR", Path(directory)):
                with self.assertRaisesRegex(OSError, "does not match this HIDRelay release"):
                    setup.permissions_source_snapshot()
                dialogs = FakeDialogs()
                with (
                    patch.object(setup, "trusted_setup_helper", return_value=False),
                    patch.object(setup, "run_setup") as run,
                ):
                    self.assertFalse(setup.request_setup(dialogs, "permissions", ("wheel",), "Allow?", "Allow", "Done."))
                run.assert_not_called()
                self.assertFalse(dialogs.questions)

    def test_bundled_helper_runs_as_isolated_python_from_stdin(self):
        snapshot = setup.permissions_source_snapshot()
        command = [sys.executable, "-I", "-S", "-c", setup.VERIFY_AND_RUN]
        with setup.setup_input(snapshot) as source:
            result = subprocess.run([*command, setup.SETUP_ADMIN_SHA256, "permissions", "invalid"], cwd="/",
                                    stdin=source, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("permissions [wheel uinput]", result.stderr)

        # A changed helper never runs, even when the caller passes its own hash.
        tampered = b"raise SystemExit(42)\n" + snapshot
        for expected in (setup.SETUP_ADMIN_SHA256, "0" * 64):
            with self.subTest(expected=expected[:8]), setup.setup_input(tampered) as source:
                result = subprocess.run([*command, expected, "permissions", "invalid"], cwd="/",
                                        stdin=source, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("Refusing to run the setup helper", result.stderr)
            self.assertIn(hashlib.sha256(tampered).hexdigest(), result.stderr)

    def test_fallback_prompt_shows_the_pinned_hash(self):
        dialogs = FakeDialogs(False)
        with patch.object(setup, "trusted_setup_helper", return_value=False):
            self.assertFalse(setup.request_setup(dialogs, "permissions", ("wheel",), "Allow?", "Allow", "Done."))
        self.assertIn(setup.SETUP_ADMIN_SHA256, dialogs.questions[0][0])
        dialogs = FakeDialogs(False)
        with patch.object(setup, "trusted_setup_helper", return_value=True):
            setup.request_setup(dialogs, "permissions", ("wheel",), "Allow?", "Allow", "Done.")
        self.assertNotIn(setup.SETUP_ADMIN_SHA256, dialogs.questions[0][0])

    def test_outdated_rule_is_updated_even_when_the_package_is_installed(self):
        self.outdated.return_value = ("wheel",)
        for source in (None, setup.DEVICE_PERMISSIONS_PACKAGE):
            dialogs = FakeDialogs(True)
            with (
                self.subTest(source=source),
                patch.object(setup, "permissions_package_installed", return_value=True),
                patch.object(setup, "permissions_package_source", return_value=source),
                patch.object(setup, "trusted_setup_helper", return_value=True),
                patch.object(setup, "run_setup", return_value=(0, "/tmp/setup log")) as run,
            ):
                setup.setup_device_access(("wheel",), dialogs)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], "permissions-rpm" if source else "permissions")
            self.assertIn("earlier HIDRelay version", dialogs.questions[0][0])
            self.assertNotIn("already installed", " ".join(dialogs.information))

    def test_invalid_permission_keys_never_elevate(self):
        with (
            tempfile.TemporaryDirectory() as state,
            patch.dict(os.environ, {"XDG_STATE_HOME": state}),
            patch.object(setup, "trusted_setup_helper", return_value=True),
            patch.object(setup.subprocess, "Popen") as popen,
        ):
            for keys in ((), ("wheel", "wheel"), ("pyside6",), ("--help",)):
                with self.subTest(keys=keys):
                    self.assertEqual(setup.run_setup("permissions", keys, FakeDialogs(), snapshot=b"x")[0], 127)
            popen.assert_not_called()

    def test_permissions_package_install_enforces_signatures_and_rejects_other_assets(self):
        source = "https://github.com/example/project/releases/download/v1.2.3/simagic-bridge-device-permissions.noarch.rpm"
        with (
            tempfile.TemporaryDirectory() as state,
            patch.dict(os.environ, {"XDG_STATE_HOME": state}),
            patch.object(setup, "supports_dnf", return_value=True),
            patch.object(setup, "permissions_release_url", return_value=source),
            patch.object(setup.subprocess, "Popen") as popen,
        ):
            self.assertEqual(setup.run_setup("permissions-rpm", ("https://example.org/unrelated.rpm",),
                                             FakeDialogs())[0], 127)
            popen.assert_not_called()
            process = popen.return_value.__enter__.return_value
            process.stdout = io.BytesIO()
            process.wait.return_value = 0
            self.assertEqual(setup.run_setup("permissions-rpm", (source,), FakeDialogs())[0], 0)
        popen.assert_called_once_with(
            ["/usr/bin/pkexec", "--disable-internal-agent", "/usr/bin/dnf", "--setopt=localpkg_gpgcheck=1",
             "--setopt=gpgcheck=1", "--setopt=*.gpgcheck=1", "--assumeyes", "install", source],
            cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )

    def test_missing_bundled_helper_never_requests_permission_setup(self):
        dialogs = FakeDialogs()
        with (
            patch.object(setup, "trusted_setup_helper", return_value=False),
            patch.object(setup, "permissions_source_snapshot", side_effect=FileNotFoundError("missing")),
            patch.object(setup, "run_setup") as run,
        ):
            self.assertFalse(setup.request_setup(dialogs, "permissions", ("wheel",), "Allow?", "Allow", "Done."))
        self.assertFalse(dialogs.questions)
        self.assertIn("Could not read the bundled setup helper", dialogs.information[0])
        run.assert_not_called()

    def test_host_permissions_path_works_without_an_allowlisted_distribution(self):
        from setup_admin import supports_dnf

        for distribution in ("cachyos", "bazzite", "linuxmint"):
            dialogs = FakeDialogs(True)
            with (
                self.subTest(distribution=distribution),
                patch.object(platform, "freedesktop_os_release", return_value={"ID": distribution}),
                patch.object(setup, "supports_dnf", wraps=supports_dnf),
                patch.object(setup, "trusted_setup_helper", return_value=False),
                patch.object(setup, "permissions_source_snapshot", return_value=b"source"),
                patch.object(setup, "run_setup", return_value=(0, "/tmp/setup log")) as run,
            ):
                setup.setup_device_access(("wheel",), dialogs)
            run.assert_called_once_with("permissions", ("wheel",), dialogs, snapshot=b"source")
            message, _ = dialogs.questions[0]
            self.assertIn("/etc/udev/rules.d/72-simagic-bridge-alpha.rules", message)
            self.assertNotIn("72-simagic-bridge-uinput.rules", message)
            self.assertIn("administrator approval", message)

    def test_local_fallback_cancellation_and_retries_use_only_the_approved_snapshot(self):
        for first_answer in (False, True):
            dialogs = FakeDialogs(first_answer, True)
            with (
                self.subTest(confirmed=first_answer),
                patch.object(setup, "trusted_setup_helper", return_value=False),
                patch.object(setup, "permissions_source_snapshot", return_value=b"source") as snapshot,
                patch.object(setup, "run_setup", side_effect=((1, "/tmp/one"), (0, "/tmp/two"))) as run,
            ):
                setup.setup_device_access(("wheel", "uinput"), dialogs)
            snapshot.assert_called_once_with()
            self.assertEqual(run.call_count, 2 if first_answer else 0)
            for call in run.call_args_list:
                self.assertIs(call.kwargs["snapshot"], snapshot.return_value)

    def test_missing_capabilities_and_containers_do_not_prompt_or_elevate(self):
        for cases, message in (({"in_container": True}, "host desktop"),
                               ({"udevadm_command": None}, "udevadm is unavailable"),
                               ({"access": False}, "Polkit (pkexec) is unavailable")):
            dialogs = FakeDialogs()
            with self.subTest(message=message), patch.object(setup, "run_setup") as run:
                for name, value in cases.items():
                    obj = setup.os if name == "access" else setup
                    with patch.object(obj, name, return_value=value):
                        setup.setup_device_access(("wheel",), dialogs)
                run.assert_not_called()
            self.assertFalse(dialogs.questions)
            self.assertIn(message, dialogs.information[0])

    def test_signed_permissions_source_prefers_cached_repository_and_checks_release_asset(self):
        source = "https://github.com/example/project/releases/download/v1.2.3/permissions.noarch.rpm"
        repo = Mock(returncode=0, stdout=setup.DEVICE_PERMISSIONS_PACKAGE + "\n")
        unavailable = Mock(returncode=1)
        for results, expected in (((repo,), setup.DEVICE_PERMISSIONS_PACKAGE),
                                  ((unavailable, Mock(returncode=0)), source),
                                  ((unavailable, Mock(returncode=22)), None)):
            with (
                self.subTest(expected=expected),
                patch.object(setup, "supports_dnf", return_value=True),
                patch.object(setup, "permissions_release_url", return_value=source),
                patch.object(setup.subprocess, "run", side_effect=results) as run,
            ):
                self.assertEqual(setup.permissions_package_source(), expected)
                self.assertEqual(run.call_count, len(results))
                if len(results) == 2:
                    self.assertIn("--head", run.call_args.args[0])
                    self.assertEqual(run.call_args.args[0][-1], source)

    def test_system_helper_and_every_parent_need_root_controlled_paths(self):
        helper = setup.SYSTEM_SETUP_HELPER
        trusted = {path: SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0) for path in helper.parents}
        trusted[helper] = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0)
        with patch.object(Path, "lstat", autospec=True, side_effect=trusted.__getitem__):
            self.assertTrue(setup.trusted_setup_helper())
            for path, mode, owner in (
                (helper, stat.S_IFLNK | 0o777, 0),
                (helper, stat.S_IFREG | 0o644, 1000),
                (helper, stat.S_IFREG | 0o664, 0),
                (helper.parent, stat.S_IFLNK | 0o777, 0),
                (helper.parent.parent, stat.S_IFDIR | 0o775, 0),
            ):
                with self.subTest(path=path, mode=mode, owner=owner), patch.dict(
                    trusted, {path: SimpleNamespace(st_mode=mode, st_uid=owner)}
                ):
                    self.assertFalse(setup.trusted_setup_helper())




class PermissionPackageFallbackTest(unittest.TestCase):
    def test_failed_package_install_offers_direct_rule_setup(self):
        calls = []

        def fake_request(dialogs, action, keys, message, label, success, *, retry=True):
            calls.append((action, retry))
            return None if action == "permissions-rpm" else True

        with patch.object(setup, "valid_permission_keys", return_value=True), \
                patch.object(setup, "in_container", return_value=False), \
                patch.object(setup, "outdated_rules", return_value=()), \
                patch.object(setup, "permissions_package_installed", return_value=False), \
                patch.object(setup, "permissions_package_source", return_value="pkg"), \
                patch.object(setup, "request_setup", side_effect=fake_request):
            setup.setup_device_access(tuple(setup.PERMISSION_MESSAGES), object())
        self.assertEqual(calls, [("permissions-rpm", False), ("permissions", True)])

    def test_successful_or_canceled_package_install_stops(self):
        for outcome in (True, False):
            calls = []

            def fake_request(dialogs, action, keys, message, label, success, *, retry=True):
                calls.append(action)
                return outcome

            with patch.object(setup, "valid_permission_keys", return_value=True), \
                    patch.object(setup, "in_container", return_value=False), \
                    patch.object(setup, "outdated_rules", return_value=()), \
                    patch.object(setup, "permissions_package_installed", return_value=False), \
                    patch.object(setup, "permissions_package_source", return_value="pkg"), \
                    patch.object(setup, "request_setup", side_effect=fake_request):
                setup.setup_device_access(tuple(setup.PERMISSION_MESSAGES), object())
            self.assertEqual(calls, ["permissions-rpm"])


if __name__ == "__main__":
    unittest.main()
