"""Check the one-time copy from the Simagic Bridge folders to the HIDRelay folders."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import app_dirs
from app_dirs import MIGRATION_MARKER, config_dir, migrate_legacy_dirs, state_dir


def snapshot(root):
    """Names, modes, contents and link targets below root."""
    entries = []
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            detail = os.readlink(path)
        elif stat.S_ISREG(info.st_mode):
            detail = path.read_bytes()
        else:
            detail = None
        entries.append((str(path.relative_to(root)), stat.S_IMODE(info.st_mode), info.st_mtime_ns, detail))
    return entries


class MigrationTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_STATE_HOME": str(self.home / "state"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.old_config = self.home / "config/assetto-corsa-ffb"
        self.old_state = self.home / "state/assetto-corsa-ffb"
        self.old_setup = self.home / "state/simagic-bridge"
        presets = self.old_config / "wheelbase-presets"
        presets.mkdir(parents=True)
        presets.chmod(0o700)
        (presets / "a.json").write_text('{"preset": 1}')
        (presets / "a.json").chmod(0o600)
        (self.old_config / "gts-lighting.sha256").write_text("abc\n")
        (self.old_config / "latest").symlink_to("wheelbase-presets/a.json")
        self.old_state.mkdir(parents=True)
        (self.old_state / "steam.log").write_text("steam\n")
        (self.old_state / "runtime").mkdir(mode=0o700)
        (self.old_state / "runtime/bridge.lock").write_text("")
        self.old_setup.mkdir(mode=0o700)
        (self.old_setup / "setup-1.log").write_text("setup\n")

    def test_dry_run_writes_nothing(self):
        before = snapshot(self.home)
        actions = migrate_legacy_dirs(dry_run=True)
        self.assertEqual(snapshot(self.home), before)
        copies = {path for action, path in actions if action == "copy"}
        self.assertIn(config_dir() / "wheelbase-presets/a.json", copies)
        self.assertIn(state_dir() / "setup-1.log", copies)
        self.assertNotIn(state_dir() / "runtime/bridge.lock", copies)
        self.assertEqual(sum(action == "mark" for action, _ in actions), 3)

    def test_copies_once_preserving_modes_and_keeps_old_folders(self):
        legacy = [snapshot(path) for path in (self.old_config, self.old_state, self.old_setup)]
        migrate_legacy_dirs()
        preset = config_dir() / "wheelbase-presets/a.json"
        self.assertEqual(preset.read_text(), '{"preset": 1}')
        self.assertEqual(stat.S_IMODE(preset.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(preset.parent.stat().st_mode), 0o700)
        self.assertEqual((config_dir() / "latest").readlink(), Path("wheelbase-presets/a.json"))
        self.assertEqual((state_dir() / "steam.log").read_text(), "steam\n")
        self.assertEqual((state_dir() / "setup-1.log").read_text(), "setup\n")
        self.assertFalse((state_dir() / "runtime").exists())
        self.assertFalse(list(config_dir().rglob(".hidrelay-*")))
        for path, before in zip((self.old_config, self.old_state, self.old_setup), legacy):
            marker = path / MIGRATION_MARKER
            self.assertIn("HIDRelay", marker.read_text())
            self.assertEqual([entry for entry in snapshot(path) if entry[0] != MIGRATION_MARKER], before)
        # Later starts do nothing, even if the user deletes a copied file on purpose.
        preset.unlink()
        self.assertEqual({action for action, _ in migrate_legacy_dirs()}, {"already-migrated"})
        self.assertFalse(preset.exists())

    def test_never_overwrites_new_files_and_resumes_after_interruption(self):
        state_dir().mkdir(parents=True)
        (state_dir() / "steam.log").write_text("new\n")
        with patch("app_dirs._copy_file", side_effect=[None, OSError("disk full")]), self.assertRaises(OSError):
            migrate_legacy_dirs()
        self.assertFalse((self.old_config / MIGRATION_MARKER).exists())
        migrate_legacy_dirs()
        self.assertEqual((state_dir() / "steam.log").read_text(), "new\n")
        self.assertEqual((config_dir() / "gts-lighting.sha256").read_text(), "abc\n")
        self.assertTrue((self.old_config / MIGRATION_MARKER).is_file())

    def test_conflicting_target_is_skipped(self):
        config_dir().mkdir(parents=True)
        (config_dir() / "wheelbase-presets").write_text("not a folder")
        actions = migrate_legacy_dirs()
        self.assertIn(("skip-conflict", config_dir() / "wheelbase-presets"), actions)
        self.assertEqual((config_dir() / "gts-lighting.sha256").read_text(), "abc\n")

    def test_symlinked_or_missing_old_folders_are_ignored(self):
        for path in (self.old_config, self.old_state, self.old_setup):
            for entry in sorted(path.rglob("*"), reverse=True):
                entry.rmdir() if entry.is_dir() and not entry.is_symlink() else entry.unlink()
            path.rmdir()
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        self.old_config.symlink_to(elsewhere)
        self.assertEqual(migrate_legacy_dirs(), [])
        self.assertFalse(config_dir().exists())

    def test_startup_failure_is_reported_not_raised(self):
        with patch("app_dirs.migrate_legacy_dirs", side_effect=PermissionError("denied")), \
                patch("sys.stderr", new_callable=io.StringIO) as error:
            self.assertEqual(app_dirs.migrate_quietly(), [])
        self.assertIn("denied", error.getvalue())

    def test_command_line_dry_run(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(app_dirs.main(["--dry-run"]), 0)
        self.assertIn(f"copy\t{config_dir() / 'gts-lighting.sha256'}", output.getvalue())
        self.assertFalse(config_dir().exists())


if __name__ == "__main__":
    unittest.main()
