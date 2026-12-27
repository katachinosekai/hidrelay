"""Private state folder and logs, log rotation, and the rejected-effect log rate limit."""

import errno
import logging
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from evdev import ecodes as e

import app_dirs
import wheel_probe
from app_dirs import PrivateLogHandler, open_private_log, private_state_dir
from check_ffb_effects import periodic
from check_motor import SimulatedHid
from motor import LogLimiter, Motor


APP = Path(__file__).resolve().parents[1] / "app"


def mode(path):
    return stat.S_IMODE(path.lstat().st_mode)


class PrivateFiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="hidrelay-private-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])
        patcher = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = self.root / "state" / "hidrelay"

    def test_state_dir_is_created_private(self):
        old = os.umask(0o022)
        try:
            self.assertEqual(private_state_dir(), self.state)
        finally:
            os.umask(old)
        self.assertEqual(mode(self.state), 0o700)

    def test_existing_state_dir_and_files_are_tightened(self):
        self.state.mkdir(parents=True)
        self.state.chmod(0o755)
        log = self.state / "bridge.log"
        log.write_text("old\n")
        log.chmod(0o644)
        backup = self.state / "bridge.log.1"
        backup.write_text("older\n")
        backup.chmod(0o664)
        private_state_dir(create=False)
        self.assertEqual(mode(self.state), 0o700)
        self.assertEqual(mode(log), 0o600)
        self.assertEqual(mode(backup), 0o600)

    def test_symlinks_are_skipped_not_followed(self):
        outside = self.root / "outside.txt"
        outside.write_text("x")
        outside.chmod(0o644)
        self.state.mkdir(parents=True)
        (self.state / "steam.log").symlink_to(outside)
        private_state_dir()
        self.assertEqual(mode(outside), 0o644)
        with self.assertRaises(OSError) as raised:
            open_private_log(self.state / "steam.log")
        self.assertEqual(raised.exception.errno, errno.ELOOP)
        self.assertEqual(outside.read_text(), "x")

    def test_symlinked_state_dir_is_not_chmodded(self):
        target = self.root / "elsewhere"
        target.mkdir()
        target.chmod(0o755)
        (target / "bridge.log").write_text("")
        (target / "bridge.log").chmod(0o644)
        self.state.parent.mkdir(parents=True)
        self.state.symlink_to(target)
        private_state_dir()
        self.assertEqual(mode(target), 0o755)
        self.assertEqual(mode(target / "bridge.log"), 0o644)

    def test_private_log_is_created_0600_and_tightened(self):
        self.state.mkdir(parents=True)
        new = self.state / "new.log"
        old = os.umask(0)
        try:
            with open_private_log(new) as log:
                log.write("line\n")
        finally:
            os.umask(old)
        self.assertEqual(mode(new), 0o600)
        loose = self.state / "loose.log"
        loose.write_text("")
        loose.chmod(0o644)
        open_private_log(loose).close()
        self.assertEqual(mode(loose), 0o600)

    def test_log_handler_rotates_with_a_size_cap(self):
        self.assertEqual((app_dirs.LOG_MAX_BYTES, app_dirs.LOG_BACKUPS), (5 * 1024 * 1024, 3))
        self.state.mkdir(parents=True)
        path = self.state / "bridge.log"
        handler = PrivateLogHandler(path, max_bytes=200)
        logger = logging.Logger("rotation-test")
        logger.addHandler(handler)
        try:
            for index in range(200):
                logger.info("line %03d %s", index, "x" * 40)
        finally:
            handler.close()
        files = sorted(p.name for p in self.state.iterdir())
        self.assertEqual(files, ["bridge.log", "bridge.log.1", "bridge.log.2", "bridge.log.3"])
        for name in files:
            self.assertLessEqual((self.state / name).stat().st_size, 200)
            self.assertEqual(mode(self.state / name), 0o600)

    def test_cli_private_state_tightens_existing_folder(self):
        self.state.mkdir(parents=True)
        self.state.chmod(0o755)
        (self.state / "bridge.log").write_text("")
        (self.state / "bridge.log").chmod(0o644)
        env = {**os.environ, "HOME": str(self.root)}
        subprocess.run([sys.executable, str(APP / "app_dirs.py"), "--quiet", "--private-state"],
                       env=env, check=True, timeout=30)
        self.assertEqual(mode(self.state), 0o700)
        self.assertEqual(mode(self.state / "bridge.log"), 0o600)

    def test_bridge_launcher_uses_private_umask_and_state(self):
        script = (APP / "hidrelay-bridge").read_text()
        self.assertIn("umask 077", script)
        self.assertIn("--private-state", script)
        self.assertIn("mkdir -p -m 700", script)

    def test_probe_log_file_is_private(self):
        self.state.mkdir(parents=True)
        log = self.state / "bridge.log"
        env = {**os.environ, "HOME": str(self.root), "PYTHONPATH": str(APP)}
        result = subprocess.run([sys.executable, str(APP / "wheel_probe.py"), "--position",
                                 "--device", str(self.root / "missing-event"), "--log-file", str(log)],
                                env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(mode(log), 0o600)
        self.assertGreater(log.stat().st_size, 0)


class RejectedEffectLog(unittest.TestCase):
    def test_limiter_skips_repeats_and_counts_them(self):
        now = [0.0]
        limiter = LogLimiter(interval=5, clock=lambda: now[0])
        self.assertEqual(limiter.allow("a"), 0)
        self.assertIsNone(limiter.allow("a"))
        self.assertEqual(limiter.allow("b"), 0)
        self.assertIsNone(limiter.allow("a"))
        now[0] = 5.0
        self.assertEqual(limiter.allow("a"), 2)
        self.assertIsNone(limiter.allow("a"))

    def test_repeated_rejected_uploads_log_once_per_interval(self):
        now = [0.0]
        target = Mock()
        target.begin_upload.return_value = SimpleNamespace(effect=SimpleNamespace(type=e.FF_RAMP, id=1))
        motor = Mock()
        motor.upload.return_value = False
        event = SimpleNamespace(type=e.EV_UINPUT, code=e.UI_FF_UPLOAD, value=0)
        with patch.object(wheel_probe, "REJECTED_LOG", LogLimiter(clock=lambda: now[0])), \
                self.assertLogs(level="INFO") as logs:
            for _ in range(1000):
                wheel_probe.log_feedback(target, event, {}, motor)
            now[0] = 10.0
            wheel_probe.log_feedback(target, event, {}, motor)
        lines = [line for line in logs.output if "FF_UPLOAD rejected" in line]
        self.assertEqual(len(lines), 2)
        self.assertIn("suppressed=999", lines[1])

    def test_repeated_rejected_waveforms_log_once_per_interval(self):
        now = [0.0]
        motor = Motor(SimulatedHid(), lambda: now[0], sine=True)
        with self.assertLogs(level="INFO") as logs:
            for _ in range(500):
                self.assertFalse(motor.upload(periodic(1, 1000, waveform=e.FF_SQUARE)))
            logging.info("end")
        lines = [line for line in logs.output if "Rejected periodic" in line]
        self.assertEqual(len(lines), 1)
        self.assertEqual(motor.rejected_uploads, 500)


if __name__ == "__main__":
    unittest.main()
